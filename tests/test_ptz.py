import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from eldercam.config import MASK, Settings
from eldercam.pipeline import Engine
from eldercam.ptz import NS, OnvifCamera, connect_camera_ptz


def soap(status, body):
    return SimpleNamespace(status_code=status, content=(
        f'<s:Envelope xmlns:s="{NS["s"]}"><s:Body>{body}</s:Body></s:Envelope>'
    ).encode())


class OnvifTests(unittest.TestCase):
    def test_hero_control_uses_the_device_login_and_explicit_onvif_login_overrides_it(self):
        cam = {"model": "DH-H5AS", "host": "camera.local", "username": "admin",
               "password": "test-only", "onvif_port": 80}
        with patch("eldercam.ptz.DahuaPtz") as native, patch("eldercam.ptz.OnvifCamera") as onvif:
            controller, info = connect_camera_ptz(cam)
            self.assertIs(controller, native.return_value)
            self.assertIs(info, native.return_value.connect.return_value)
            onvif.assert_not_called()
            controller, _ = connect_camera_ptz({**cam, "onvif_username": "ptz", "onvif_password": "separate"})
            self.assertIs(controller, onvif.return_value)
            onvif.assert_called_once_with("camera.local", 80, "ptz", "separate")

    def test_legacy_username_token_is_used_only_after_soap_auth_fault(self):
        camera = OnvifCamera("camera.local", 80, "tester", "test-only")
        fault = soap(400, "<s:Fault><s:Code><s:Value>ter:NotAuthorized</s:Value></s:Code></s:Fault>")
        with patch("eldercam.ptz.requests.post", side_effect=[fault, soap(200, "<OK/>")]) as send:
            camera._call(camera.device_url, "<GetProfiles/>")
        first, second = [call.kwargs for call in send.call_args_list]
        self.assertIs(first["auth"], camera._digest)
        self.assertNotIn(b"UsernameToken", first["data"])
        self.assertIsNone(second["auth"])
        self.assertIn(b"UsernameToken", second["data"])

    def test_rejected_http_digest_is_not_retried_with_another_auth_mode(self):
        camera = OnvifCamera("camera.local", 80, "tester", "test-only")
        with patch("eldercam.ptz.requests.post", return_value=soap(401, "")) as send:
            with self.assertRaisesRegex(PermissionError, "rejected the ONVIF login"):
                camera._call(camera.device_url, "<GetProfiles/>")
        self.assertEqual(send.call_count, 1)

    def test_manual_move_includes_camera_timeout(self):
        camera = OnvifCamera("camera.local", 80, "tester", "test-only")
        camera.ptz_url, camera.profile = camera.device_url, "profile"
        with patch.object(camera, "_call") as call:
            camera.move(0.3, 0)
        self.assertIn("<tptz:Timeout>PT1S</tptz:Timeout>", call.call_args.args[1])


class FollowTests(unittest.TestCase):
    def test_follow_keeps_target_when_another_person_enters_and_yields_to_manual_move(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = Settings(Path(folder) / "settings.json")
            settings.update({"ptz": {"follow": True}})
            engine = Engine(settings, Mock())
            engine.ptz = Mock()
            engine.source = Mock()
            engine.source.status.return_value = {"active_source": "rtsp"}
            self.addCleanup(engine.stop)

            target = SimpleNamespace(id=1, box=(73, 25, 99, 75), hits=4)
            newcomer = SimpleNamespace(id=2, box=(2, 25, 24, 75), hits=4)
            now = time.time()
            engine._follow([target], 100, 100, 0.5, now)
            engine._follow_command.result(timeout=2)
            engine._follow([newcomer, target], 100, 100, 0.5, now + 2)
            engine._follow_command.result(timeout=2)
            self.assertEqual(engine.ptz.move.call_count, 2)
            self.assertTrue(all(call.args[0] > 0 for call in engine.ptz.move.call_args_list))

            engine._manual_until = now + 8
            engine._follow([target], 100, 100, 0.5, now + 4)
            self.assertEqual(engine.ptz.move.call_count, 2)
            engine.people = [{"id": target.id}]
            engine.select_follow_target(target.id)
            engine._follow([newcomer], 100, 100, 0.5, now + 9)
            self.assertEqual(engine.ptz.move.call_count, 2)

    def test_onvif_password_is_masked_and_remains_saved(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = Settings(Path(folder) / "settings.json")
            settings.update({"camera": {"onvif_password": "test-only"}})
            self.assertEqual(settings.public()["camera"]["onvif_password"], MASK)
            settings.update({"camera": {"onvif_password": MASK}})
            self.assertEqual(settings.get("camera.onvif_password"), "test-only")
