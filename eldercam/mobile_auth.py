"""Approved-email sign-in for the ElderCam mobile app."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import smtplib
import ssl
import threading
import time
from collections import deque
from dataclasses import dataclass
from email.message import EmailMessage

COOKIE = "eldercam_mobile"
SESSION_TTL = 12 * 60 * 60
CODE_TTL = 5 * 60
RESEND_SECONDS = 45
ATTEMPTS = 5


def normalize_email(value: str) -> str | None:
    email = value.strip().lower()
    if len(email) <= 254 and re.fullmatch(r"[a-z0-9.!#$%&'*+\-/=?^_`{|}~]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+", email):
        return email
    return None


def send_sign_in_code(cfg: dict, email: str, code: str, reference: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = "Your ElderCam sign-in code"
    msg["From"] = cfg["sender"] or cfg["username"]
    msg["To"] = email
    msg.set_content(f"Your ElderCam sign-in code is {code}.\n\n"
                    f"Request reference: {reference}\n"
                    "This code can be used once and expires in 5 minutes. "
                    "If you did not request this code, you can ignore this email.")
    with smtplib.SMTP(cfg["smtp_host"], int(cfg["smtp_port"]), timeout=10) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        if cfg["username"]:
            smtp.login(cfg["username"], cfg["password"])
        smtp.send_message(msg)


@dataclass
class Challenge:
    email: str
    digest: bytes
    expires: float
    attempts: int = ATTEMPTS


class MobileAccess:
    def __init__(self, settings, store):
        self.settings, self.store = settings, store
        self._secret = secrets.token_bytes(32)
        self._lock = threading.Lock()
        self._challenges: dict[str, Challenge] = {}
        self._requests: deque[tuple[float, str]] = deque()
        self._last_request: dict[str, float] = {}

    def role(self, email: str) -> str | None:
        if not self.settings.get("auth.mobile.enabled"):
            return None
        role = (self.settings.get("auth.mobile.approved") or {}).get(email)
        return role if role in ("viewer", "admin") else None

    def start(self, email: str, client: str) -> tuple[str, str | None] | None:
        """Reserve a request. Every accepted request receives an opaque reference."""
        now = time.monotonic()
        with self._lock:
            while self._requests and self._requests[0][0] <= now - CODE_TTL:
                self._requests.popleft()
            if len(self._requests) >= 60 or sum(key == client for _, key in self._requests) >= 10:
                return None
            self._requests.append((now, client))
            self._challenges = {key: ch for key, ch in self._challenges.items() if ch.expires > now}
            self._last_request = {key: ts for key, ts in self._last_request.items() if ts > now - RESEND_SECONDS}
            key = secrets.token_urlsafe(24)
            if email in self._last_request:
                return key, None
            self._last_request[email] = now
            if not self.role(email):
                return key, None
            self._challenges = {prior: ch for prior, ch in self._challenges.items() if ch.email != email}
            code = f"{secrets.randbelow(1_000_000):06d}"
            self._challenges[key] = Challenge(email, self._digest(key, code), now + CODE_TTL)
            return key, code

    def _digest(self, key: str, code: str) -> bytes:
        return hmac.digest(self._secret, f"{key}:{code}".encode(), "sha256")

    def discard(self, key: str) -> None:
        with self._lock:
            self._challenges.pop(key, None)

    def verify(self, key: str, code: str) -> str | None:
        with self._lock:
            challenge = self._challenges.get(key)
            if challenge is None:
                return None
            if time.monotonic() >= challenge.expires or not self.role(challenge.email):
                del self._challenges[key]
                return None
            if hmac.compare_digest(challenge.digest, self._digest(key, code)):
                del self._challenges[key]
                return challenge.email
            challenge.attempts -= 1
            if not challenge.attempts:
                del self._challenges[key]
            return None

    @staticmethod
    def _session_key(token: str) -> str:
        return "mobile:" + hashlib.sha256(token.encode()).hexdigest()

    def new_session(self, email: str, previous: str | None) -> str:
        if previous:
            self.logout(previous)
        token = secrets.token_urlsafe(32)
        self.store.add_session(self._session_key(token), email, SESSION_TTL)
        return token

    def session(self, token: str | None) -> tuple[str, str] | None:
        if not token:
            return None
        email = self.store.get_session(self._session_key(token))
        role = self.role(email) if email else None
        return (email, role) if role else None

    def logout(self, token: str) -> None:
        self.store.delete_session(self._session_key(token))
