"""Remote access through a Cloudflare Tunnel (no router port-forwarding, HTTPS included).

* Quick tunnel (no account): a random https://xxxx.trycloudflare.com address that changes on restart;
  ElderCam sends the new address to Telegram automatically.
* Named tunnel (permanent, e.g. app.eldercam.live): create it in the Cloudflare dashboard and paste its
  token in Settings > Remote access.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import ROOT

log = logging.getLogger("eldercam.tunnel")
CANDIDATES = [
    ROOT / "tools" / "cloudflared.exe",
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "cloudflared" / "cloudflared.exe",
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "cloudflared" / "cloudflared.exe",
]


def find_cloudflared() -> str | None:
    found = shutil.which("cloudflared")
    if found:
        return found
    return next((str(p) for p in CANDIDATES if p.exists()), None)


class Tunnel:
    def __init__(self, settings, port: int, on_url=None):
        self.settings, self.port, self.on_url = settings, port, on_url
        self.proc: subprocess.Popen | None = None
        self.url = ""
        self.error = ""
        self.failures = 0
        self.retry_at = 0.0
        self._lock = threading.Lock()

    def status(self) -> dict:
        return {"enabled": self.settings.get("remote.tunnel"), "running": bool(self.proc and self.proc.poll() is None),
                "url": self.url, "error": self.error, "installed": bool(find_cloudflared())}

    def apply(self, allowed: bool = True) -> None:
        """Start or stop to match settings. Never exposes the dashboard before an account exists."""
        want = self.settings.get("remote.tunnel") and allowed
        running = self.proc and self.proc.poll() is None
        if want and not running:
            if time.time() < self.retry_at:   # back off after failures (Cloudflare rate-limits quick tunnels)
                return
            self.start()
        elif not want and running:
            self.stop()

    def _kill_strays(self) -> None:
        """Stop tunnels left behind by an earlier ElderCam process that crashed (only ElderCam's own)."""
        try:
            import psutil
        except ImportError:
            return
        for p in psutil.process_iter(["name", "cmdline"]):
            try:
                cmd = " ".join(p.info["cmdline"] or [])
                if (p.info["name"] or "").lower().startswith("cloudflared") and (
                        f"127.0.0.1:{self.port}" in cmd or "--token" in cmd) and p.pid != getattr(self.proc, "pid", None):
                    p.terminate()
                    log.info("Stopped leftover tunnel process %s", p.pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

    def start(self) -> None:
        with self._lock:
            self._kill_strays()
            exe = find_cloudflared()
            if not exe:
                self.error = "cloudflared is not installed (see README: Remote access)."
                return
            token = self.settings.get("remote.tunnel_token")
            if token:
                cmd = [exe, "tunnel", "--no-autoupdate", "run", "--token", token]
                self.url = self.settings.get("remote.public_url") or ""
            else:
                cmd = [exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{self.port}"]
                self.url = ""
            self.error = ""
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            threading.Thread(target=self._read, args=(self.proc, bool(token)), daemon=True).start()
            log.info("Cloudflare tunnel starting (%s)", "named" if token else "quick")

    def _read(self, proc: subprocess.Popen, named: bool) -> None:
        recent: list[str] = []
        for line in proc.stdout:
            recent = (recent + [line.strip()])[-5:]
            if not named and not self.url:
                m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
                if m:
                    self.url = m.group(0)
                    self.failures = 0
                    log.info("Remote dashboard: %s", self.url)
                    if self.on_url:
                        self.on_url(self.url)
            if "ERR" in line and "Unauthorized" in line:
                self.error = "Tunnel token rejected by Cloudflare."
        proc.wait()
        if proc is self.proc:
            self.failures += 1
            delay = min(30 * 2 ** (self.failures - 1), 600)
            self.retry_at = time.time() + delay
            self.error = self.error or f"Tunnel stopped (exit code {proc.returncode}); retrying in {delay}s."
            log.warning("Cloudflare tunnel stopped (exit %s); retrying in %ss. Last output: %s",
                        proc.returncode, delay, " | ".join(recent)[-300:])

    def stop(self) -> None:
        with self._lock:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            self.proc = None
            self.url = ""
