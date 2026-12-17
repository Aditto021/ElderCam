"""Always-on operation on Windows: background supervisor, auto-restart, keep-awake, start at sign-in.

    python -m eldercam supervise        run in the background and restart ElderCam if it ever stops
    python -m eldercam autostart on     start the supervisor automatically when you sign in to Windows
    python -m eldercam autostart off
    python -m eldercam stop             stop the background ElderCam
"""
from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import DATA_DIR, ROOT

LOG_DIR = DATA_DIR / "logs"
PID_FILE = DATA_DIR / "supervisor.pid"
STARTUP_DIR = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
SHORTCUT = STARTUP_DIR / "ElderCam.lnk"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def keep_awake() -> None:
    """Ask Windows not to sleep while ElderCam runs (no power settings are changed; it ends when ElderCam ends)."""
    if sys.platform == "win32":
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)


def console_python() -> str:
    """python.exe next to the running interpreter (pythonw.exe has no console streams for logging)."""
    exe = Path(sys.executable)
    candidate = exe.with_name("python.exe")
    return str(candidate if candidate.exists() else exe)


_MUTEX = None


def _single_instance() -> bool:
    global _MUTEX
    if sys.platform != "win32":
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    _MUTEX = kernel32.CreateMutexW(None, False, "Local\\ElderCamSupervisor")  # held until this process exits
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def supervise() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = logging.getLogger("eldercam.supervisor")
    handler = RotatingFileHandler(LOG_DIR / "supervisor.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    if not _single_instance():
        log.info("Supervisor already running; exiting.")
        return
    PID_FILE.write_text(str(os.getpid()))
    keep_awake()
    log.info("Supervisor started (pid %s)", os.getpid())
    backoff = 5
    while True:
        started = time.time()
        server_log = open(LOG_DIR / "eldercam.log", "a", encoding="utf-8", errors="replace")
        if (LOG_DIR / "eldercam.log").stat().st_size > 5_000_000:  # simple rotation
            server_log.close()
            os.replace(LOG_DIR / "eldercam.log", LOG_DIR / "eldercam.old.log")
            server_log = open(LOG_DIR / "eldercam.log", "a", encoding="utf-8", errors="replace")
        proc = subprocess.Popen([console_python(), "-m", "eldercam", "serve"], cwd=ROOT, stdout=server_log,
                                stderr=subprocess.STDOUT, creationflags=NO_WINDOW,
                                env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"})
        code = proc.wait()
        server_log.close()
        ran = time.time() - started
        backoff = 5 if ran > 300 else min(backoff * 2, 120)
        log.info("ElderCam stopped (exit %s after %.0fs); restarting in %ss", code, ran, backoff)
        time.sleep(backoff)


def stop() -> str:
    if not PID_FILE.exists():
        return "ElderCam is not running in the background."
    pid = PID_FILE.read_text().strip()
    subprocess.run(["taskkill", "/PID", pid, "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
    PID_FILE.unlink(missing_ok=True)
    return "Background ElderCam stopped."


def running() -> bool:
    if not PID_FILE.exists():
        return False
    out = subprocess.run(["tasklist", "/FI", f"PID eq {PID_FILE.read_text().strip()}"], capture_output=True,
                         text=True, creationflags=NO_WINDOW).stdout
    return "python" in out.lower()


def start_background() -> str:
    if running():
        return "ElderCam is already running in the background."
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    subprocess.Popen([str(pythonw if pythonw.exists() else sys.executable), "-m", "eldercam", "supervise"],
                     cwd=ROOT, creationflags=NO_WINDOW | getattr(subprocess, "DETACHED_PROCESS", 0),
                     close_fds=True)
    return "ElderCam started in the background."


def autostart(enable: bool) -> str:
    if not enable:
        SHORTCUT.unlink(missing_ok=True)
        return "ElderCam will no longer start automatically."
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    target = pythonw if pythonw.exists() else Path(sys.executable)
    ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{SHORTCUT}');"
          f"$s.TargetPath='{target}';$s.Arguments='-m eldercam supervise';"
          f"$s.WorkingDirectory='{ROOT}';$s.Description='ElderCam home safety monitoring';"
          f"$s.IconLocation='{target},0';$s.Save()")
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                       creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "Could not create the startup shortcut")
    return f"ElderCam will start automatically when you sign in ({SHORTCUT})."
