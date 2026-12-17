"""Firebase identities and short, server-side dashboard sessions."""
from __future__ import annotations

import re
import secrets
import threading
import time
from dataclasses import dataclass
from functools import partial
from urllib.parse import quote

import requests
from google.auth import exceptions
from google.auth.transport.requests import Request
from google.oauth2.id_token import verify_firebase_token

from .auth import ROLES

SESSION_SECONDS = 300
WEB_FIELDS = ("apiKey", "authDomain", "projectId", "appId")


class AccessDenied(Exception):
    pass


class FirebaseUnavailable(Exception):
    pass


@dataclass(frozen=True)
class GoogleSession:
    uid: str
    email: str
    role: str
    expires: int


class FirebaseAccess:
    def __init__(self, config: dict):
        self.enabled = config.get("enabled") is True
        web = config.get("web") or {}
        self.web_config = {key: web.get(key) for key in WEB_FIELDS}
        self._lock = threading.Lock()
        self._sessions: dict[str, GoogleSession] = {}

    @property
    def ready(self) -> bool:
        return self.enabled and all(isinstance(value, str) and value for value in self.web_config.values()) \
            and bool(re.fullmatch(r"[a-z][a-z0-9-]{4,29}", self.web_config["projectId"]))

    def authorize(self, token: str) -> GoogleSession:
        if not self.ready:
            raise FirebaseUnavailable("Google sign-in has not been configured.")
        if not 100 <= len(token) <= 8192:
            raise AccessDenied("Invalid Google sign-in.")
        project = self.web_config["projectId"]
        try:
            claims = verify_firebase_token(token, partial(Request(), timeout=5), audience=project)
        except exceptions.TransportError as exc:
            raise FirebaseUnavailable("Firebase sign-in is temporarily unavailable.") from exc
        except (ValueError, exceptions.GoogleAuthError) as exc:
            raise AccessDenied("Invalid or expired Google sign-in.") from exc

        now = int(time.time())
        email, uid, expires = claims.get("email"), claims.get("sub"), claims.get("exp")
        provider = claims.get("firebase")
        if (claims.get("iss") != f"https://securetoken.google.com/{project}"
                or not isinstance(provider, dict) or provider.get("sign_in_provider") != "google.com"
                or claims.get("email_verified") is not True
                or not isinstance(email, str) or not re.fullmatch(r"[^/@\s]+@[^/@\s]+", email)
                or not isinstance(uid, str) or not 0 < len(uid) <= 128
                or type(expires) is not int or expires <= now):
            raise AccessDenied("Sign in with a Google account that has a verified email.")

        email = email.lower()
        url = (f"https://firestore.googleapis.com/v1/projects/{project}/databases/(default)"
               f"/documents/cameraAccess/{quote(email, safe='')}")
        try:
            response = requests.get(url, headers={"Authorization": f"Bearer {token}"},
                                    timeout=(3, 5), allow_redirects=False)
            if response.status_code in (401, 403, 404):
                raise AccessDenied("This email is not approved for camera access.")
            if response.status_code != 200:
                raise FirebaseUnavailable("The camera access list is temporarily unavailable.")
            fields = response.json().get("fields", {})
            role = fields.get("role", {}).get("stringValue")
            if fields.get("enabled", {}).get("booleanValue") is not True or role not in ROLES:
                raise AccessDenied("This email is not approved for camera access.")
        except (requests.RequestException, ValueError) as exc:
            raise FirebaseUnavailable("The camera access list is temporarily unavailable.") from exc
        return GoogleSession(uid, email, role, min(expires, now + SESSION_SECONDS))

    def new_session(self, identity: GoogleSession, previous: str | None) -> str:
        with self._lock:
            now = time.time()
            self._sessions = {token: user for token, user in self._sessions.items() if user.expires > now}
            current = self._sessions.pop(previous, None) if previous else None
            token = previous if current and current.uid == identity.uid else secrets.token_urlsafe(32)
            self._sessions[token] = identity
            return token

    def session(self, token: str | None) -> GoogleSession | None:
        with self._lock:
            identity = self._sessions.get(token) if token else None
            if identity and identity.expires > time.time():
                return identity
            if token:
                self._sessions.pop(token, None)
            return None

    def logout(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(token, None)
