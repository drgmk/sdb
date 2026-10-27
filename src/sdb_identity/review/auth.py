"""Trusted-proxy authentication for the review web application."""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from hashlib import sha256
import hmac
import json
from pathlib import Path
import time

from sqlalchemy.orm import Session, sessionmaker

from ..access import UserService


@dataclass(frozen=True)
class ReviewPrincipal:
    username: str
    is_admin: bool


class ReviewAuthorizer:
    """Resolve an active SDB administrator from header or shared session."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        user_header: str,
        session_secret: bytes | str,
    ) -> None:
        self.user_header = str(user_header).strip()
        self.users = UserService(session_factory)
        self.session_secret = (
            session_secret.encode("utf-8")
            if isinstance(session_secret, str) else bytes(session_secret)
        )
        if not self.user_header:
            raise ValueError("review authentication requires a user header")
        if len(self.session_secret) < 32:
            raise ValueError("review session secret must contain at least 32 bytes")

    def principal(self, headers: object) -> ReviewPrincipal:
        username = str(headers.get(self.user_header, "")).strip()
        if not username:
            username = self._session_username(headers.get("Cookie")) or ""
        if not username:
            raise PermissionError("authentication is required")
        if any(character in username for character in "\r\n\0"):
            raise PermissionError("invalid authenticated username")
        user = self.users.get(username)
        if user is None:
            raise PermissionError("application user is not registered")
        if user.disabled:
            raise PermissionError("application user is disabled")
        if not user.is_admin:
            raise PermissionError("administrator access is required")
        return ReviewPrincipal(username=username, is_admin=True)

    def _session_username(self, cookie_header: object, *, now=None) -> str | None:
        token = _cookie_value(cookie_header, "sdf_session")
        if not token:
            return None
        payload, separator, signature = token.partition(".")
        if not separator:
            return None
        try:
            payload_bytes = payload.encode("ascii")
        except UnicodeEncodeError:
            return None
        expected = _urlsafe_encode(hmac.new(
            self.session_secret, payload_bytes, sha256,
        ).digest())
        if not hmac.compare_digest(signature, expected):
            return None
        try:
            values = json.loads(_urlsafe_decode(payload))
            expires = int(values["expires"])
            username = str(values["username"]).strip()
        except (KeyError, TypeError, ValueError, UnicodeDecodeError,
                binascii.Error, json.JSONDecodeError):
            return None
        now = int(time.time() if now is None else now)
        if expires < now or not username:
            return None
        return username


def read_session_secret(path: str | Path) -> bytes:
    value = Path(path).expanduser().resolve().read_bytes().strip()
    if len(value) < 32:
        raise ValueError("review session secret must contain at least 32 bytes")
    return value


def _cookie_value(header: object, name: str) -> str | None:
    for part in str(header or "").split(";"):
        key, separator, value = part.strip().partition("=")
        if separator and key == name:
            return value
    return None


def _urlsafe_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _urlsafe_decode(value: str) -> str:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding).decode("utf-8")


def normalize_base_path(value: str | None) -> str:
    path = str(value or "").strip()
    if not path or path == "/":
        return ""
    if not path.startswith("/"):
        path = "/" + path
    return path.rstrip("/")
