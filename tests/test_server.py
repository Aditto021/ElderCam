"""Settings, accounts, alert escalation and web-server security (no camera needed)."""
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest import mock

from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient

from eldercam.alerts import Escalation
from eldercam.auth import Accounts, hash_password, verify_password
from eldercam.config import MASK, Settings
from eldercam.pipeline import Engine
from eldercam.ptz import password_digest
from eldercam.server import create_app
from eldercam.store import Store


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.settings = Settings(root / "settings.json")
        self.store = Store(root / "test.db")

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()


class FallAlarmTests(Fixture):
    def test_recovery_clears_only_the_matching_fall(self):
        engine = Engine(self.settings, self.store)
        with mock.patch.object(engine.notifier, "notify"):
            first = engine.raise_event("fall", "Fall detected", "Person 1 fell", track_id=1)
            second = engine.raise_event("fall", "Fall detected", "Person 2 fell", track_id=2)
            engine.raise_event("recovered", "Recovered", "Person 1 got up", track_id=1)
            self.assertEqual(self.store.get_event(first["id"])["status"], "resolved")
            self.assertEqual(self.store.get_event(second["id"])["status"], "open")
            engine.raise_event("recovered", "Recovered", "Person 2 got up", track_id=2)
            self.assertEqual(self.store.open_critical(), [])

    def test_alert_reaches_dashboard_even_when_snapshot_cannot_be_saved(self):
        Accounts(self.settings, self.store).create("admin", "longpassword", "admin")
        engine = Engine(self.settings, self.store)
        with TestClient(create_app(self.settings, self.store, engine, start_engine=False)) as client:
            self.assertTrue(client.post("/api/login", json={"username": "admin", "password": "longpassword"}).is_success)
            with client.websocket_connect("/ws/events") as ws:
                self.assertEqual(ws.receive_json()["kind"], "status")
                with mock.patch("eldercam.pipeline.MEDIA_DIR", Path(self.tmp.name) / "media"), \
                        mock.patch.object(Path, "write_bytes", side_effect=OSError("Full disk")), \
                        mock.patch.object(engine.notifier, "notify") as notify, \
                        self.assertLogs("eldercam.engine", level="WARNING"):
                    event = engine.raise_event("fall", "Fall detected", "Person 1 fell", track_id=1, jpeg=b"example")
                update = ws.receive_json()
                self.assertEqual(update["kind"], "event")
                self.assertEqual(update["event"]["id"], event["id"])
                self.assertEqual(update["event"]["severity"], "critical")
                notify.assert_called_once_with(event, None)


class SettingsTests(Fixture):
    def test_secrets_are_masked_and_preserved(self):
        self.settings.update({"camera": {"password": "secret123"}, "alerts": {"telegram": {"bot_token": "tok"}}})
        public = self.settings.public()
        self.assertEqual(public["camera"]["password"], MASK)
        self.assertNotIn("auth", public)
        self.assertNotIn("secret_key", public)
        self.settings.update({"camera": {"password": MASK, "host": "10.0.0.5"}})
        self.assertEqual(self.settings.get("camera.password"), "secret123")
        self.assertEqual(self.settings.get("camera.host"), "10.0.0.5")

    def test_only_changes_are_saved(self):
        self.settings.update({"fall": {"confirm_s": 3}})
        saved = Settings(self.settings.path)
        self.assertEqual(saved.get("fall.confirm_s"), 3)
        self.assertNotIn("drop_ratio", self.settings.path.read_text())

    def test_auth_cannot_be_changed_through_update(self):
        self.settings.update({"auth": {"users": {"evil": {}}}})
        self.assertEqual(self.settings.get("auth.users"), {})


class AuthTests(Fixture):
    def test_password_hashing(self):
        rec = hash_password("correct horse")
        self.assertTrue(verify_password("correct horse", rec))
        self.assertFalse(verify_password("wrong", rec))

    def test_accounts(self):
        acc = Accounts(self.settings, self.store)
        with self.assertRaises(ValueError):
            acc.create("bob", "short")
        acc.create("Admin", "longpassword", "admin")
        self.assertTrue(acc.check("admin", "longpassword"))
        with self.assertRaises(ValueError):
            acc.delete("admin")  # last admin
        token = acc.new_session("admin")
        self.assertEqual(acc.session_user(token), "admin")
        acc.set_password("admin", "anotherpassword")
        self.assertIsNone(acc.session_user(token))  # old sessions end on password change

    def test_onvif_digest(self):
        self.assertEqual(len(password_digest(b"0123456789abcdef", "2026-01-01T00:00:00.000Z", "pw")), 28)


class EscalationTests(Fixture):
    def test_calls_when_unacknowledged_and_stops_when_handled(self):
        notifier = mock.Mock()
        self.settings.update({"alerts": {"escalation_s": 0, "call_repeats": 1, "call": {"enabled": True}}})
        esc = Escalation(self.settings, notifier, self.store)
        eid = self.store.add_event(time.time(), "fall", "critical", "Fall", "msg")
        esc.start(self.store.get_event(eid))
        esc.tick()
        notifier.call.assert_called_once()
        self.assertEqual(self.store.get_event(eid)["escalated"], 1)

        eid2 = self.store.add_event(time.time(), "fall", "critical", "Fall", "msg")
        esc.start(self.store.get_event(eid2))
        self.store.update_event(eid2, status="acknowledged")
        esc.tick()
        self.assertEqual(notifier.call.call_count, 1)

    def test_without_call_channel_reminds_and_does_not_claim_a_call(self):
        notifier = mock.Mock()
        self.settings.update({"alerts": {"escalation_s": 0, "call_repeats": 1}})
        esc = Escalation(self.settings, notifier, self.store)
        eid = self.store.add_event(time.time(), "fall", "critical", "Fall", "msg")
        esc.start(self.store.get_event(eid))
        esc.tick()
        notifier.call.assert_not_called()
        notifier.send_text.assert_called_once()
        self.assertEqual(self.store.get_event(eid)["escalated"], 0)


class FakeEngine:
    live_jpeg, raw_frame, live_seq, event_seq = b"", None, 0, 0
    event_feed = []
    notifier = mock.Mock()

    def status(self):
        return {"camera": {}, "people": [], "open_alerts": []}

    def acknowledge(self, eid, who, false_alarm=False):
        return f"ok {who}"


class ServerTests(Fixture):
    def setUp(self):
        super().setUp()
        self.engine = FakeEngine()
        self.app = create_app(self.settings, self.store, self.engine, start_engine=False)
        self.client = TestClient(self.app)

    def test_first_run_setup_only_from_this_computer(self):
        r = self.client.get("/dashboard", follow_redirects=False)
        self.assertEqual(r.headers["location"], "/setup")
        # TestClient's address is not loopback, like a request arriving from the internet.
        r = self.client.post("/api/setup", json={"username": "a", "password": "longpassword"})
        self.assertEqual(r.status_code, 403)

    def test_live_video_skips_frames_while_browser_is_busy(self):
        Accounts(self.settings, self.store).create("admin", "longpassword", "admin")
        self.client.post("/api/login", json={"username": "admin", "password": "longpassword"})
        # Give this test direct control over the producer while the browser is decoding.
        self.engine.live_seq, self.engine.live_jpeg = 1, b"first"
        with self.client.websocket_connect("/ws/video?mode=pull") as video:
            video.send_text("next")
            self.assertEqual(video.receive_bytes(), b"first")
            self.engine.live_seq, self.engine.live_jpeg = 2, b"stale"
            time.sleep(0.05)
            self.engine.live_seq, self.engine.live_jpeg = 3, b"latest"
            video.send_text("next")
            self.assertEqual(video.receive_bytes(), b"latest")
            video.send_text("next")
            self.assertEqual(video.receive_bytes(), b"")

    def test_wifi_alarm_is_delivered_to_a_local_dashboard(self):
        Accounts(self.settings, self.store).create("admin", "longpassword", "admin")
        local = TestClient(self.app, client=("192.168.10.20", 5000))
        local.post("/api/login", json={"username": "admin", "password": "longpassword"})
        with local.websocket_connect("/ws/events") as listener:
            self.assertEqual(listener.receive_json()["kind"], "status")
            blocked = local.post("/api/wifi-alarm-test", headers={"cf-connecting-ip": "1.2.3.4"})
            self.assertEqual(blocked.status_code, 403)
            self.assertTrue(local.post("/api/wifi-alarm-test").is_success)
            for _ in range(4):
                if listener.receive_json()["kind"] == "wifi_alarm_test":
                    break
            else:
                self.fail("The dashboard did not receive the Wi-Fi alarm test.")
        self.assertEqual(self.store.open_critical(), [])

    def test_talk_forwards_audio_for_an_admin_and_closes_the_speaker(self):
        Accounts(self.settings, self.store).create("admin", "longpassword", "admin")
        self.client.post("/api/login", json={"username": "admin", "password": "longpassword"})
        frame = bytes(320)
        with mock.patch("eldercam.server.Speaker") as speaker:
            channel = speaker.return_value
            channel.sample_rate = 8000
            delivered = Event()
            channel.send_pcm.side_effect = lambda _frame: delivered.set()
            with self.client.websocket_connect("/ws/audio/talk") as mic:
                self.assertEqual(mic.receive_json(), {"sample_rate": 8000})
                mic.send_bytes(frame)
                self.assertTrue(delivered.wait(5))
        channel.open.assert_called_once()
        channel.send_pcm.assert_called_once_with(frame)
        channel.close.assert_called_once()

    def test_tunnel_requests_are_not_local(self):
        local = TestClient(self.app, client=("127.0.0.1", 5000))
        r = local.post("/api/setup", json={"username": "a", "password": "longpassword"},
                       headers={"cf-connecting-ip": "1.2.3.4"})
        self.assertEqual(r.status_code, 403)
        r = local.post("/api/setup", json={"username": "admin", "password": "longpassword"})
        self.assertEqual(r.status_code, 200)

    def test_login_flow_and_protection(self):
        Accounts(self.settings, self.store).create("admin", "longpassword", "admin")
        self.assertEqual(self.client.get("/api/status").status_code, 401)
        self.assertEqual(self.client.get("/media/2026-01-01/event_1.jpg").status_code, 401)
        r = self.client.post("/api/login", json={"username": "admin", "password": "nope"})
        self.assertEqual(r.status_code, 401)
        r = self.client.post("/api/login", json={"username": "admin", "password": "longpassword"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get("/api/status").status_code, 200)
        self.assertEqual(self.client.get("/api/settings").json()["camera"]["password"], "")
        # Encoded "../" so the client sends it as-is; the server must refuse to leave the media folder.
        self.assertEqual(self.client.get("/media/%2e%2e/settings.json").status_code, 404)
        self.assertEqual(self.client.get("/media/..%5c..%5celdercam%5cconfig.py").status_code, 404)

    def test_cross_site_requests_blocked(self):
        Accounts(self.settings, self.store).create("admin", "longpassword", "admin")
        self.client.post("/api/login", json={"username": "admin", "password": "longpassword"})
        r = self.client.post("/api/test-alarm", headers={"origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)

    def test_viewer_cannot_change_settings(self):
        acc = Accounts(self.settings, self.store)
        acc.create("admin", "longpassword", "admin")
        acc.create("family", "longpassword", "viewer")
        self.client.post("/api/login", json={"username": "family", "password": "longpassword"})
        self.assertEqual(self.client.put("/api/settings", json={"camera": {"host": "x"}}).status_code, 403)
        self.assertEqual(self.client.get("/api/events").status_code, 200)

    def test_login_rate_limit(self):
        Accounts(self.settings, self.store).create("admin", "longpassword", "admin")
        with mock.patch("eldercam.server.asyncio.sleep", new=mock.AsyncMock()):
            codes = [self.client.post("/api/login", json={"username": "admin", "password": "x"}).status_code
                     for _ in range(6)]
        self.assertEqual(codes[-1], 429)


class FirebaseServerTests(Fixture):
    def setUp(self):
        super().setUp()
        self.settings.set("auth.firebase", {"enabled": True, "web": {
            "apiKey": "test-key", "authDomain": "eldercam-test.firebaseapp.com",
            "projectId": "eldercam-test", "appId": "test-app",
        }})
        self.engine = FakeEngine()
        self.client = TestClient(create_app(self.settings, self.store, self.engine, start_engine=False),
                                 base_url="https://eldercam.example")
        self.headers = {"Authorization": "Bearer " + "x" * 128}

    def claims(self, **overrides):
        return {"iss": "https://securetoken.google.com/eldercam-test", "sub": "google-user",
                "email": "Viewer@example.com", "email_verified": True, "exp": int(time.time()) + 3600,
                "firebase": {"sign_in_provider": "google.com"}, **overrides}

    def test_legacy_session_cannot_open_google_only_camera(self):
        old = Accounts(self.settings, self.store)
        old.create("admin", "longpassword", "admin")
        self.client.cookies.set("eldercam_session", old.new_session("admin"))
        self.assertEqual(self.client.get("/api/snapshot.jpg").status_code, 401)
        self.assertEqual(self.client.post("/api/login", json={"username": "admin", "password": "longpassword"}).status_code, 403)
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("wss://eldercam.example/ws/video?mode=pull"):
                pass

    def test_welcome_and_camera_setup_handoff(self):
        data = {"host": "camera.example", "username": "camera-admin", "password": "device-password"}
        home = self.client.get("/")
        self.assertIn('href="/connect"', home.text)
        self.assertEqual(self.client.get("/connect", follow_redirects=False).headers["location"], "/login?next=connect")
        self.assertEqual(self.client.post("/api/camera/connect", json=data).status_code, 401)
        record = mock.Mock(status_code=200)
        record.json.return_value = {"fields": {"enabled": {"booleanValue": True}, "role": {"stringValue": "admin"}}}
        with mock.patch("eldercam.firebase_access.verify_firebase_token", return_value=self.claims()), \
             mock.patch("eldercam.firebase_access.requests.get", return_value=record):
            self.assertEqual(self.client.post("/api/auth/google", headers=self.headers).status_code, 200)
        self.assertIn("Connect a camera", self.client.get("/connect").text)
        with mock.patch("eldercam.server.test_connection", side_effect=[{"ok": False, "error": "No video"}, {"ok": True}]), \
             mock.patch.object(self.engine, "settings_changed", create=True) as apply_camera:
            original = self.settings.get("camera.host")
            self.assertEqual(self.client.post("/api/camera/connect", json=data).status_code, 422)
            self.assertEqual(self.settings.get("camera.host"), original)
            self.assertEqual(self.client.post("/api/camera/connect", json=data).status_code, 200)
            apply_camera.assert_called_once()
        self.assertEqual(self.settings.get("camera.host"), "camera.example")
        self.assertIn("Live monitoring", self.client.get("/dashboard").text)

    def test_only_verified_google_claims_reach_firestore(self):
        invalid = [self.claims(email_verified=False), self.claims(iss="https://securetoken.google.com/other"),
                   self.claims(firebase={"sign_in_provider": "password"})]
        with mock.patch("eldercam.firebase_access.verify_firebase_token", side_effect=invalid), \
             mock.patch("eldercam.firebase_access.requests.get") as firestore:
            for _ in invalid:
                self.assertEqual(self.client.post("/api/auth/google", headers=self.headers).status_code, 403)
        firestore.assert_not_called()

    def test_allowlist_controls_role_and_revocation_closes_live_video(self):
        response = mock.Mock(status_code=200)
        response.json.return_value = {"fields": {"enabled": {"booleanValue": True},
                                                 "role": {"stringValue": "viewer"}}}
        with mock.patch("eldercam.firebase_access.verify_firebase_token", return_value=self.claims()) as verify, \
             mock.patch("eldercam.firebase_access.requests.get", return_value=response) as firestore:
            r = self.client.post("/api/auth/google", headers=self.headers)
            self.assertEqual(r.status_code, 200)
            self.assertIn("Secure", r.headers["set-cookie"])
            self.assertIn("HttpOnly", r.headers["set-cookie"])
            self.assertEqual(verify.call_args.kwargs["audience"], "eldercam-test")
            self.assertTrue(firestore.call_args.args[0].endswith("/cameraAccess/viewer%40example.com"))
            self.assertEqual(self.client.get("/api/me").json()["role"], "viewer")
            self.assertEqual(self.client.get("/api/settings").status_code, 403)
            self.engine.live_seq, self.engine.live_jpeg = 1, b"camera frame"
            self.assertEqual(self.client.get("/api/snapshot.jpg").content, b"camera frame")
            with self.client.websocket_connect("wss://eldercam.example/ws/video?mode=pull") as video:
                video.send_text("next")
                self.assertEqual(video.receive_bytes(), b"camera frame")
                response.status_code = 403
                self.assertEqual(self.client.post("/api/auth/google", headers=self.headers).status_code, 403)
                video.send_text("next")
                with self.assertRaises(WebSocketDisconnect) as closed:
                    video.receive_bytes()
                self.assertEqual(closed.exception.code, 4401)
            self.assertEqual(self.client.get("/api/snapshot.jpg").status_code, 401)


if __name__ == "__main__":
    unittest.main()
