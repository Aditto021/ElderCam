"""Settings stored in data/settings.json (never committed: it holds camera and alert secrets)."""
from __future__ import annotations

import copy
import json
import os
import secrets
import threading
from pathlib import Path

from . import DATA_DIR

SETTINGS_PATH = DATA_DIR / "settings.json"
MASK = "********"

DEFAULTS: dict = {
    "camera": {
        "name": "Living room",
        "source": "rtsp",              # rtsp | file | webcam | auto (USB, then RTSP)
        "host": "",
        "model": "DH-H5AS",            # ONVIF hardware name: used to find the camera again if its IP changes
        "rtsp_port": 554,
        "onvif_port": 80,
        "username": "admin",
        "password": "",
        "onvif_username": "",
        "onvif_password": "",
        "channel": 1,
        "subtype": 0,                  # 0 = main (native resolution), 1 = sub stream
        "preview_height": 0,           # 0 = native dashboard output; otherwise cap preview height
        "rtsp_url": "",                # optional full override, e.g. for a different camera brand
        "file": "",
        "webcam_index": 0,
    },
    "detection": {
        "model": "models/yolo26n-pose_640_openvino_model",
        "imgsz": 640,
        "device": "xpu",               # xpu (laptop graphics chip) or cpu
        "conf": 0.3,
        "max_fps": 10,
    },
    "fall": {
        "lying_angle": 60,             # torso tilt (deg from vertical) that counts as lying
        "upright_angle": 35,
        "drop_ratio": 0.30,            # head must drop this fraction of body height ...
        "drop_window_s": 2.0,          # ... within this many seconds before lying
        "confirm_s": 2.0,              # lying must last this long to confirm a fall
        "floor_alert_s": 20,           # lying outside a bed zone this long = person on floor
        "recover_s": 5,                # upright this long after a fall = recovered
    },
    "inactivity": {"enabled": True, "minutes": 60, "motion_threshold": 0.015},
    "absence": {"enabled": False, "minutes": 180, "start": "08:00", "end": "21:00"},
    "night": {"start": "22:00", "end": "06:30", "bed_exit_alert": True, "door_alert": True},
    "help_gesture": {"enabled": True, "hold_s": 3},
    "visitors": {"enabled": True},
    "zones": [],                       # {id, name, type: bed|door|danger|chair, points: [[x, y] 0..1], enabled}
    "alerts": {
        "escalation_s": 120,           # call if a critical alert is not acknowledged in this time
        "call_repeats": 2,
        "cooldown_s": 300,
        "telegram": {"enabled": False, "bot_token": "", "chat_ids": []},
        "email": {"enabled": False, "smtp_host": "smtp.gmail.com", "smtp_port": 587,
                  "username": "", "password": "", "sender": "", "recipients": []},
        "call": {"enabled": False, "provider": "callmebot", "callmebot_users": [],
                 "twilio_sid": "", "twilio_token": "", "twilio_from": "", "twilio_to": []},
    },
    "recording": {"clips": True, "pre_s": 8, "post_s": 8, "retention_days": 30},
    "privacy": {"live_mode": "normal"},     # normal | blur | skeleton
    "ptz": {"follow": False, "speed": 0.5},
    "report": {"daily_telegram": True, "time": "21:00"},
    "remote": {"tunnel": False, "tunnel_token": "", "public_url": ""},
    "server": {"host": "0.0.0.0", "port": 8000},
    "auth": {"users": {}, "firebase": {"enabled": False, "web": {}},
             "mobile": {"enabled": False, "approved": {}, "allow_loopback_http": False}},
}

# Dotted paths of values that must never be sent to the browser in clear text.
SECRET_PATHS = [
    "camera.password",
    "camera.onvif_password",
    "alerts.telegram.bot_token",
    "alerts.email.password",
    "alerts.call.twilio_token",
    "remote.tunnel_token",
]


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _diff(data: dict, base: dict) -> dict:
    """Only the values that differ from the defaults, so improved defaults reach existing installs."""
    out = {}
    for key, value in data.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            sub = _diff(value, base[key])
            if sub:
                out[key] = sub
        elif key not in base or base[key] != value:
            out[key] = value
    return out


def _get(d: dict, path: str):
    for part in path.split("."):
        if not isinstance(d, dict) or part not in d:
            return None
        d = d[part]
    return d


def _set(d: dict, path: str, value) -> None:
    parts = path.split(".")
    for part in parts[:-1]:
        d = d.setdefault(part, {})
    d[parts[-1]] = value


class Settings:
    """Thread-safe settings with atomic saves."""

    def __init__(self, path: Path = SETTINGS_PATH):
        self.path = Path(path)
        self._lock = threading.RLock()
        self.version = 0
        stored = {}
        if self.path.exists():
            stored = json.loads(self.path.read_text(encoding="utf-8-sig"))  # tolerate hand edits with a BOM
        self._data = _merge(DEFAULTS, stored)
        if not self._data.get("secret_key"):
            self._data["secret_key"] = secrets.token_hex(32)
            self.save()

    def get(self, path: str | None = None):
        with self._lock:
            return copy.deepcopy(self._data if path is None else _get(self._data, path))

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(_diff(self._data, DEFAULTS), indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
            self.version += 1

    def update(self, changes: dict) -> None:
        """Merge changes. Masked secrets coming back from the browser keep their stored value."""
        with self._lock:
            changes = copy.deepcopy(changes)
            changes.pop("auth", None)
            changes.pop("secret_key", None)
            for path in SECRET_PATHS:
                if _get(changes, path) == MASK:
                    _set(changes, path, _get(self._data, path))
            # Lists (zones, chat ids) replace rather than merge.
            self._data = _merge(self._data, changes)
            self.save()

    def set(self, path: str, value) -> None:
        with self._lock:
            _set(self._data, path, value)
            self.save()

    def public(self) -> dict:
        """Settings safe to send to the browser: secrets masked, auth data removed."""
        data = self.get()
        data.pop("auth", None)
        data.pop("secret_key", None)
        for path in SECRET_PATHS:
            if _get(data, path):
                _set(data, path, MASK)
        return data
