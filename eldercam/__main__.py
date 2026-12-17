"""ElderCam command line.

    python -m eldercam                      start the monitoring server and dashboard
    python -m eldercam create-user NAME     create a dashboard account (asks for a password)
    python -m eldercam reset                reset accounts, or everything (asks first)
    python -m eldercam start | stop         run / stop ElderCam in the background (auto-restarts)
    python -m eldercam autostart on|off     start ElderCam when you sign in to Windows
    python -m eldercam analyze VIDEO...     run fall detection on recorded video
"""
from __future__ import annotations

import getpass
import logging
import shutil
import sys


def reset() -> None:
    from . import DATA_DIR, MEDIA_DIR
    print("ElderCam reset\n"
          "  1) Accounts only: delete all dashboard usernames/passwords. Next visit to\n"
          "     http://localhost:8000 asks you to create a new admin account.\n"
          "  2) Everything: accounts, settings (camera password, alert setup, zones),\n"
          "     events, snapshots and clips. The AI model and test videos are kept.\n"
          "  3) Cancel")
    choice = input("Choose 1, 2 or 3: ").strip()
    if choice == "1":
        from .config import Settings
        from .store import Store
        settings = Settings()
        settings.set("auth.users", {})
        store = Store()
        store._exec("DELETE FROM sessions")
        print("All accounts deleted. Start ElderCam and open http://localhost:8000 to create a new admin.")
    elif choice == "2":
        if input("Type RESET to delete everything: ").strip() != "RESET":
            print("Cancelled.")
            return
        for name in ("settings.json", "eldercam.db", "eldercam.db-journal"):
            (DATA_DIR / name).unlink(missing_ok=True)
        shutil.rmtree(MEDIA_DIR, ignore_errors=True)
        print("ElderCam is reset to factory settings. Start it and open http://localhost:8000.")
    else:
        print("Cancelled.")


def main() -> None:
    args = sys.argv[1:]
    cmd = args[0] if args else "serve"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        datefmt="%H:%M:%S")
    import importlib.util
    missing = [m for m in ("cv2", "fastapi", "uvicorn", "ultralytics", "openvino") if importlib.util.find_spec(m) is None]
    if missing:
        sys.exit(f"ElderCam: missing package '{missing[0]}'. You are probably using the wrong Python.\n"
                 "Start ElderCam by double-clicking start_eldercam.bat, or run:\n"
                 "    .venv\\Scripts\\python -m eldercam\n"
                 "(If .venv does not exist yet, follow 'Install' in README.md.)")

    if cmd == "analyze":
        from .offline import main as analyze_main
        analyze_main(args[1:])
    elif cmd == "create-user":
        from .auth import Accounts
        from .config import Settings
        from .store import Store
        if len(args) < 2:
            sys.exit("Usage: python -m eldercam create-user NAME [admin|viewer]")
        role = args[2] if len(args) > 2 else "admin"
        password = getpass.getpass(f"Password for {args[1]}: ")
        if password != getpass.getpass("Repeat password: "):
            sys.exit("Passwords do not match.")
        try:
            Accounts(Settings(), Store()).create(args[1], password, role)
        except ValueError as exc:
            sys.exit(str(exc))
        print(f"Created {role} account '{args[1].lower()}'.")
    elif cmd == "reset":
        reset()
    elif cmd in ("supervise", "start", "stop", "autostart"):
        from . import service
        if cmd == "supervise":
            service.supervise()
        elif cmd == "start":
            print(service.start_background())
        elif cmd == "stop":
            print(service.stop())
        else:
            print(service.autostart((args[1] if len(args) > 1 else "on").lower() != "off"))
    elif cmd == "serve":
        from .server import run
        run()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
