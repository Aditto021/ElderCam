"""Keeps the last few seconds of annotated video and writes event clips (H.264 MP4, plays in any browser)."""
from __future__ import annotations

import logging
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

log = logging.getLogger("eldercam.recorder")

try:
    import imageio_ffmpeg
    FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:  # pragma: no cover
    FFMPEG = None


class ClipRecorder:
    def __init__(self, pre_s: float = 8, post_s: float = 8):
        self.pre_s, self.post_s = pre_s, post_s
        self.buffer: deque = deque()          # (ts, jpeg bytes)
        self.jobs: list[dict] = []
        self._lock = threading.Lock()

    def configure(self, pre_s: float, post_s: float) -> None:
        self.pre_s, self.post_s = pre_s, post_s

    def add(self, ts: float, jpeg: bytes) -> None:
        with self._lock:
            self.buffer.append((ts, jpeg))
            while self.buffer and ts - self.buffer[0][0] > max(self.pre_s, 1):
                self.buffer.popleft()
            finished = []
            for job in self.jobs:
                job["frames"].append((ts, jpeg))
                if ts >= job["until"]:
                    finished.append(job)
            for job in finished:
                self.jobs.remove(job)
                threading.Thread(target=self._encode, args=(job,), daemon=True).start()

    def record(self, path: Path, on_done=None) -> bool:
        """Start a clip: frames from the buffer plus the next post_s seconds."""
        if not FFMPEG:
            return False
        with self._lock:
            self.jobs.append({"path": Path(path), "frames": list(self.buffer),
                              "until": time.time() + self.post_s, "on_done": on_done})
        return True

    def _encode(self, job: dict) -> None:
        frames = job["frames"]
        if len(frames) < 2:
            return
        fps = max(1.0, min(30.0, (len(frames) - 1) / max(frames[-1][0] - frames[0][0], 0.1)))
        path: Path = job["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        cmd = [FFMPEG, "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", f"{fps:.2f}",
               "-c:v", "mjpeg", "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "27",
               "-pix_fmt", "yuv420p", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
               "-movflags", "+faststart", str(path)]
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            for _, jpeg in frames:
                proc.stdin.write(jpeg)
            proc.stdin.close()
            err = proc.stderr.read().decode(errors="ignore")
            if proc.wait(timeout=120) != 0:
                raise RuntimeError(err[:300])
            if job["on_done"]:
                job["on_done"](path)
        except Exception as exc:
            log.warning("Clip encoding failed: %s", exc)
