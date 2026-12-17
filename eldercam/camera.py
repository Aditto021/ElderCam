"""Background video reader for the Dahua camera (RTSP), a local file or a webcam."""
from __future__ import annotations

import logging
import os
import socket
import sys
import threading
import time
from urllib.parse import quote, urlsplit

import cv2
import numpy as np

log = logging.getLogger("eldercam.camera")

# TCP is more reliable than UDP for RTSP over Wi-Fi.
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")
RTSP_OPEN_TIMEOUT_MS = 4500
RTSP_READ_TIMEOUT_MS = 2500


def rtsp_url(cam: dict, mask_password: bool = False) -> str:
    if cam.get("rtsp_url"):
        return cam["rtsp_url"]
    user = quote(cam.get("username", ""), safe="")
    password = "****" if mask_password else quote(cam.get("password", ""), safe="")
    auth = f"{user}:{password}@" if user else ""
    return (f"rtsp://{auth}{cam['host']}:{cam.get('rtsp_port', 554)}"
            f"/cam/realmonitor?channel={cam.get('channel', 1)}&subtype={cam.get('subtype', 0)}")


def describe_source(cam: dict) -> str:
    if cam["source"] == "file":
        return f"file {cam.get('file')}"
    if cam["source"] == "webcam":
        return f"webcam {cam.get('webcam_index', 0)}"
    if cam["source"] == "auto":
        return "USB webcam with Wi-Fi fallback"
    if cam.get("rtsp_url"):
        return "Custom RTSP camera"
    if not cam.get("host"):
        return "Camera setup required"
    return f"RTSP camera at {cam['host']}"


def camera_modes(cam: dict) -> tuple[str, ...]:
    return ("webcam", "rtsp") if cam["source"] == "auto" else (cam["source"],)


class VideoSource:
    """Keeps only the newest frame so analysis never falls behind the live picture."""

    def __init__(self, cam: dict):
        self.cam = dict(cam)
        self._lock = threading.Lock()
        self._frame: np.ndarray | None = None
        self._ts = 0.0
        self._seq = 0
        self._frame_source: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.connected = False
        self.error = ""
        self.fps = 0.0
        self.resolution = (0, 0)
        self.last_frame_time = 0.0
        self.connected_since = 0.0

    # ------------------------------------------------------------------ control
    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="video-source", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=8)

    def latest(self):
        with self._lock:
            return self._frame, self._ts, self._seq, self._frame_source

    def status(self) -> dict:
        return {
            "connected": self.connected,
            "error": self.error,
            "fps": round(self.fps, 1),
            "resolution": list(self.resolution),
            "source": describe_source(self.cam),
            "mode": self.cam["source"],
            "active_source": self._frame_source if self.connected else None,
            "last_frame_age": round(time.time() - self.last_frame_time, 1) if self.last_frame_time else None,
        }

    # ------------------------------------------------------------------ reading
    def _open(self, src: str):
        if src == "file":
            path = self.cam.get("file", "")
            if not path or not os.path.isfile(path):
                raise RuntimeError(f"Video file not found: {path}")
            return cv2.VideoCapture(path)
        if src == "webcam":
            index = int(self.cam.get("webcam_index", 0))
            backend = cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_ANY
            return cv2.VideoCapture(index, backend)
        if not self.cam.get("rtsp_url"):
            if not self.cam.get("host"):
                raise RuntimeError("Camera address not set. Enter it in Settings > Camera.")
            if not self.cam.get("password"):
                raise RuntimeError("Camera password not set. Enter it in Settings > Camera.")
        return cv2.VideoCapture(rtsp_url(self.cam), cv2.CAP_FFMPEG, [
            cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, RTSP_OPEN_TIMEOUT_MS,
            cv2.CAP_PROP_READ_TIMEOUT_MSEC, RTSP_READ_TIMEOUT_MS,
        ])

    def _open_error(self, source: str) -> str:
        if source == "webcam":
            index = self.cam.get("webcam_index", 0)
            return (f"Could not open webcam {index}. Check that Windows lists the camera, that camera "
                    "access for desktop apps is enabled, and that no other app is using it.")
        if source == "file":
            return "Could not open the video file. Check the path and file format."
        address = urlsplit(rtsp_url(self.cam))
        try:
            with socket.create_connection((address.hostname, address.port or 554), timeout=1.5):
                pass
        except (OSError, ValueError):
            return "Could not reach the RTSP port. Check the camera's power, Wi-Fi, IP address and port."
        return ("The RTSP port is reachable, but the video stream did not open. "
                "Check the device username and password, RTSP access and stream selection.")

    def _run(self) -> None:
        backoff = 2.0
        while not self._stop.is_set():
            errors = []
            for mode in camera_modes(self.cam):
                if self._stop.is_set():
                    return
                cap = None
                try:
                    cap = self._open(mode)
                    if not cap.isOpened():
                        raise RuntimeError(self._open_error(mode))
                    self._read_loop(cap, mode)
                except (RuntimeError, ValueError, cv2.error) as exc:
                    if self.connected:
                        backoff = 2.0
                    errors.append(str(exc) if isinstance(exc, RuntimeError) else "Invalid or unsupported camera settings.")
                finally:
                    self.connected = False
                    if cap is not None:
                        cap.release()
            error = " ".join(errors)
            if error and self.error != error:
                log.warning("Video source: %s", error)
            self.error = error
            self._stop.wait(backoff)
            backoff = min(backoff * 1.5, 5.0)

    def _read_loop(self, cap, mode: str) -> None:
        is_file = mode == "file"
        file_fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        frame_interval = 1.0 / file_fps if is_file else 0.0
        count, window_start, next_due = 0, time.time(), time.time()
        failures = 0
        last_good = time.monotonic()
        while not self._stop.is_set():
            ok, frame = cap.read()
            if not ok or frame is None:
                if is_file:  # loop recorded video for demos and testing
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    ok, frame = cap.read()
                    if not ok:
                        raise RuntimeError("Could not read video file.")
                else:
                    failures += 1
                    if failures > 25 or (mode == "rtsp" and time.monotonic() - last_good >= RTSP_READ_TIMEOUT_MS / 1000):
                        raise RuntimeError("Video stream stopped sending frames.")
                    self._stop.wait(0.05)
                    continue
            failures = 0
            last_good = time.monotonic()
            now = time.time()
            with self._lock:
                self._frame, self._ts = frame, now
                self._seq += 1
                self._frame_source = mode
            self.last_frame_time = now
            self.resolution = (frame.shape[1], frame.shape[0])
            if not self.connected:
                self.connected, self.error, self.connected_since = True, "", now
                self.fps = 0.0
                log.info("Video connected: %s (%dx%d)", mode, frame.shape[1], frame.shape[0])
            count += 1
            if now - window_start >= 2.0:
                self.fps = count / (now - window_start)
                count, window_start = 0, now
            if frame_interval:
                next_due += frame_interval
                delay = next_due - time.time()
                if delay > 0:
                    time.sleep(delay)
                else:
                    next_due = time.time()


def test_connection(cam: dict, timeout: float = 12.0) -> dict:
    """Open the source once and grab a frame. Used by the Settings page."""
    mode = cam["source"]
    if mode == "auto":
        checks = {key: test_connection({**cam, "source": key}, timeout) for key in camera_modes(cam)}
        error = " ".join(result["error"] for result in checks.values() if not result["ok"])
        return {"ok": not error, "error": error, "checks": checks}
    result: dict = {}

    def attempt():
        cap = None
        try:
            src = VideoSource(cam)
            cap = src._open(mode)
            if not cap.isOpened():
                result.update(ok=False, error=src._open_error(mode))
                return
            ok, frame = cap.read()
            if ok and frame is not None:
                result.update(ok=True, resolution=[frame.shape[1], frame.shape[0]])
            else:
                result.update(ok=False, error="Connected but no video frames received.")
        except RuntimeError as exc:
            result.update(ok=False, error=str(exc))
        except (ValueError, cv2.error):
            result.update(ok=False, error="Invalid or unsupported camera settings.")
        finally:
            if cap is not None:
                cap.release()

    t = threading.Thread(target=attempt, daemon=True)
    t.start()
    t.join(timeout)
    return result or {"ok": False, "error": "Timed out connecting to the camera."}
