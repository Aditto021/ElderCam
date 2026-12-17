"""Mobile email-code sign-in and access to the shared monitoring service."""
from unittest import mock

from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient

from eldercam import mobile_auth
from eldercam.auth import Accounts
from eldercam.server import create_app
from tests.test_server import FakeEngine, Fixture


class MobileTests(Fixture):
    def setUp(self):
        super().setUp()
        self.settings.set("auth.mobile", {
            "enabled": True, "approved": {"care@example.com": "viewer", "admin@example.com": "admin"},
        })
        self.settings.set("alerts.email.sender", "eldercam@example.com")
        self.engine = FakeEngine()
        self.app = create_app(self.settings, self.store, self.engine, start_engine=False)
        self.client = TestClient(self.app, base_url="https://testserver")
        delivery = mock.patch.object(mobile_auth, "send_sign_in_code")
        self.send = delivery.start()
        self.addCleanup(delivery.stop)

    def request_code(self, email):
        response = self.client.post("/api/mobile/request-code", json={"email": email})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["challenge"]

    def verify(self, key, code):
        return self.client.post("/api/mobile/verify-code", json={"challenge": key, "code": code})

    def sign_in(self, email):
        key = self.request_code(email)
        response = self.verify(key, self.send.call_args.args[2])
        self.assertEqual(response.status_code, 200, response.text)
        return response

    def test_requires_email_verification_and_code_is_single_use(self):
        Accounts(self.settings, self.store).create("webadmin", "long-password", "admin")
        self.client.post("/api/login", json={"username": "webadmin", "password": "long-password"})
        self.assertEqual(self.client.get("/api/mobile/session").status_code, 401)
        self.assertEqual(self.client.get("/mobile/dashboard", follow_redirects=False).headers["location"], "/mobile")
        self.assertEqual(self.client.get("/mobile").status_code, 200)
        key = self.request_code(" CARE@example.com ")
        _, email, code, _ = self.send.call_args.args
        self.assertEqual(email, "care@example.com")
        self.assertEqual(self.verify(key, "112233" if code != "112233" else "332211").status_code, 401)
        response = self.verify(key, code)
        self.assertEqual(response.status_code, 200)
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        self.assertIn("Secure", response.headers["set-cookie"])
        self.assertIn("SameSite=strict", response.headers["set-cookie"])
        self.assertEqual(self.verify(key, code).status_code, 401)
        self.assertEqual(self.client.get("/api/me").json()["role"], "viewer")
        self.assertEqual(self.client.get("/api/events").status_code, 200)
        self.assertEqual(self.client.get("/api/audio/listen").status_code, 403)
        self.assertEqual(self.client.get("/api/camera/light").status_code, 403)

    def test_unapproved_request_has_same_response_shape_without_email(self):
        key = self.request_code("outside@example.com")
        self.send.assert_not_called()
        self.assertEqual(self.verify(key, "112233").status_code, 401)
        key = self.request_code("care@example.com")
        repeated_key = self.request_code("care@example.com")
        self.assertNotEqual(key, repeated_key)
        self.send.assert_called_once()

    def test_resend_replaces_old_code_and_attempt_limit_is_enforced(self):
        with mock.patch.object(mobile_auth.time, "monotonic", return_value=100):
            key = self.request_code("care@example.com")
            old_code = self.send.call_args.args[2]
        with mock.patch.object(mobile_auth.time, "monotonic", return_value=160):
            replacement = self.request_code("care@example.com")
            new_code = self.send.call_args.args[2]
            self.assertEqual(self.verify(key, old_code).status_code, 401)
            wrong = "112233" if new_code != "112233" else "332211"
            for _ in range(mobile_auth.ATTEMPTS):
                self.assertEqual(self.verify(replacement, wrong).status_code, 401)
            self.assertEqual(self.verify(replacement, new_code).status_code, 401)

    def test_revocation_applies_to_live_video(self):
        self.sign_in("admin@example.com")
        self.engine.live_jpeg = b"simulated frame"
        try:
            with self.client.websocket_connect("wss://testserver/ws/video?mode=pull") as video:
                video.send_text("next")
                self.assertEqual(video.receive_bytes(), self.engine.live_jpeg)
                self.settings.set("auth.mobile.approved", {})
                video.send_text("next")
                with self.assertRaises(WebSocketDisconnect) as closed:
                    video.receive_bytes()
                self.assertEqual(closed.exception.code, 4401)
        finally:
            self.engine.live_jpeg = b""
        self.assertEqual(self.client.get("/api/status").status_code, 401)

    def test_https_required_and_logout_invalidates_cookie(self):
        with TestClient(self.app) as insecure:
            response = insecure.post("/api/mobile/request-code", json={"email": "care@example.com"})
            self.assertEqual(response.status_code, 403)
        self.sign_in("admin@example.com")
        cookie = self.client.cookies.get(mobile_auth.COOKIE)
        self.assertEqual(self.client.get("/api/camera/light").json(), {"enabled": None})
        self.assertEqual(self.client.post("/api/mobile/logout").status_code, 200)
        self.client.cookies.set(mobile_auth.COOKIE, cookie)
        self.assertEqual(self.client.get("/api/status").status_code, 401)
