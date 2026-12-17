"""Camera handoff and independent diagnostics for the two inputs."""
import threading
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from eldercam import camera
from eldercam.config import DEFAULTS
from eldercam.overlay import draw
from eldercam.tracker import Track


class CameraTests(unittest.TestCase):
    def setUp(self):
        self.config = {**DEFAULTS["camera"], "source": "auto", "password": "test-only"}
        self.frame = np.zeros((4, 6, 3), dtype=np.uint8)

    def test_usb_loss_moves_to_rtsp_and_preserves_frame_sequence(self):
        usb_seen = threading.Event()
        unplugged = threading.Event()
        switched = threading.Event()
        source = camera.VideoSource(self.config)
        usb = Mock()
        wifi = Mock()
        usb.get.return_value = wifi.get.return_value = 30.0

        usb_reads = 0

        def read_usb():
            nonlocal usb_reads
            usb_reads += 1
            if usb_reads == 1:
                return True, self.frame
            usb_seen.set()
            unplugged.wait(2)
            return False, None

        def read_wifi():
            switched.set()
            time.sleep(0.01)
            return True, self.frame

        usb.read.side_effect = read_usb
        wifi.read.side_effect = read_wifi
        with patch.object(source, "_open", side_effect=[usb, wifi]) as opened:
            source.start()
            try:
                self.assertTrue(usb_seen.wait(2))
                self.assertEqual(source.status()["active_source"], "webcam")
                usb_sequence = source.latest()[2]
                unplugged.set()
                self.assertTrue(switched.wait(3))
                deadline = time.monotonic() + 1
                while source.status()["active_source"] != "rtsp" and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(source.status()["active_source"], "rtsp")
                self.assertGreater(source.latest()[2], usb_sequence)
            finally:
                unplugged.set()
                source.stop()
        self.assertEqual([args.args[0] for args in opened.call_args_list], ["webcam", "rtsp"])
        usb.release.assert_called_once()
        wifi.release.assert_called_once()

    def test_auto_test_reports_each_input(self):
        usb, wifi = Mock(), Mock()
        usb.isOpened.return_value = False
        wifi.read.return_value = (True, self.frame)
        with patch.object(camera.VideoSource, "_open", side_effect=[usb, wifi]):
            result = camera.test_connection(self.config)
        self.assertFalse(result["ok"])
        self.assertIn("Could not open webcam", result["checks"]["webcam"]["error"])
        self.assertEqual(result["checks"]["rtsp"], {"ok": True, "resolution": [6, 4]})
        usb.release.assert_called_once()
        wifi.release.assert_called_once()

    def test_1080p_output_keeps_pose_aligned_with_the_camera_frame(self):
        frame = np.zeros((1620, 2880, 3), dtype=np.uint8)
        points = np.zeros((17, 3), dtype=np.float32)
        points[0] = (1440, 810, 0.9)
        track = Track(1, (900, 300, 2100, 1300), 0.9, points)

        preview = draw(frame, [track], [], [], output_size=(1920, 1080))

        self.assertEqual(preview.shape, (1080, 1920, 3))
        np.testing.assert_array_equal(preview[540, 960], [255, 255, 255])
        np.testing.assert_array_equal(points[0, :2], [1440, 810])
