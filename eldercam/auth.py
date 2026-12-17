"""Dashboard accounts: salted PBKDF2 password hashes, session tokens, and login rate limiting."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time

SESSION_TTL = 30 * 86400
ITERATIONS = 240_000
ROLES = ("admin", "viewer")


def hash_password(password: str, salt: str | None = None) -> dict:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), ITERATIONS).hex()
    return {"salt": salt, "hash": digest}


def verify_password(password: str, record: dict) -> bool:
    return hmac.compare_digest(hash_password(password, record["salt"])["hash"], record["hash"])


def validate_new_password(password: str) -> str | None:
    if len(password) < 8:
        return "Password must be at least 8 characters."
    return None


class LoginLimiter:
    """5 failed attempts from one address locks it out for 5 minutes."""

    def __init__(self, max_failures: int = 5, lockout: float = 300):
        self.max_failures, self.lockout = max_failures, lockout
        self.failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def blocked(self, key: str) -> bool:
        with self._lock:
            recent = [t for t in self.failures.get(key, []) if time.time() - t < self.lockout]
            self.failures[key] = recent
            return len(recent) >= self.max_failures

    def fail(self, key: str) -> None:
        with self._lock:
            self.failures.setdefault(key, []).append(time.time())

    def clear(self, key: str) -> None:
        with self._lock:
            self.failures.pop(key, None)


class Accounts:
    def __init__(self, settings, store):
        self.settings, self.store = settings, store

    def users(self) -> dict:
        return self.settings.get("auth.users") or {}

    def has_users(self) -> bool:
        return bool(self.users())

    def create(self, username: str, password: str, role: str = "viewer") -> None:
        username = username.strip().lower()
        if not username or not username.replace("_", "").replace(".", "").isalnum():
            raise ValueError("Username may contain only letters, numbers, dots and underscores.")
        if role not in ROLES:
            raise ValueError("Role must be admin or viewer.")
        if problem := validate_new_password(password):
            raise ValueError(problem)
        users = self.users()
        users[username] = {**hash_password(password), "role": role, "created": time.time()}
        self.settings.set("auth.users", users)

    def delete(self, username: str) -> None:
        users = self.users()
        if users.get(username, {}).get("role") == "admin" and sum(u["role"] == "admin" for u in users.values()) <= 1:
            raise ValueError("Cannot delete the last admin account.")
        users.pop(username, None)
        self.settings.set("auth.users", users)
        self.store.delete_user_sessions(username)

    def set_password(self, username: str, password: str) -> None:
        if problem := validate_new_password(password):
            raise ValueError(problem)
        users = self.users()
        users[username].update(hash_password(password))
        self.settings.set("auth.users", users)
        self.store.delete_user_sessions(username)

    def check(self, username: str, password: str) -> bool:
        record = self.users().get(username.strip().lower())
        if not record:
            hash_password(password)  # same timing whether or not the user exists
            return False
        return verify_password(password, record)

    def role(self, username: str) -> str | None:
        return self.users().get(username, {}).get("role")

    def new_session(self, username: str) -> str:
        token = secrets.token_urlsafe(32)
        self.store.add_session(token, username.strip().lower(), SESSION_TTL)
        return token

    def session_user(self, token: str | None) -> str | None:
        if not token:
            return None
        user = self.store.get_session(token)
        return user if user and user in self.users() else None
