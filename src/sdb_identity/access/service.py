from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..models.access import User


@dataclass(frozen=True)
class UserSummary:
    username: str
    is_admin: bool
    disabled: bool


class UserService:
    """Manage authorization for identities authenticated outside SDB."""

    def __init__(self, session_factory: sessionmaker[Session]):
        self.sessions = session_factory

    def add(self, username: str, *, admin: bool = False) -> User:
        clean = self.normalize_username(username)
        with self.sessions.begin() as session:
            if session.get(User, clean) is not None:
                raise ValueError(f"user already exists: {clean}")
            value = User(username=clean, is_admin=bool(admin), disabled=False)
            session.add(value)
            session.flush()
            return value

    def set_admin(self, username: str, enabled: bool) -> User:
        return self._update(username, is_admin=bool(enabled))

    def set_disabled(self, username: str, disabled: bool) -> User:
        return self._update(username, disabled=bool(disabled))

    def get(self, username: str) -> UserSummary | None:
        clean = self.normalize_username(username)
        with self.sessions() as session:
            value = session.get(User, clean)
            return None if value is None else self._summary(value)

    def require_active(self, username: str) -> UserSummary:
        """Validate attribution to a registered user; this is not authentication."""
        user = self.get(username)
        if user is None:
            raise ValueError(
                f"actor {username!r} is not registered in this database; "
                "use 'sdb user list' to check usernames"
            )
        if user.disabled:
            raise ValueError(f"actor {user.username!r} is disabled in this database")
        return user

    def list(self) -> list[UserSummary]:
        with self.sessions() as session:
            return [
                self._summary(value)
                for value in session.scalars(
                    select(User).order_by(User.username)
                )
            ]

    def _update(self, username: str, **values: bool) -> User:
        clean = self.normalize_username(username)
        with self.sessions.begin() as session:
            value = session.get(User, clean)
            if value is None:
                raise KeyError(f"user not found: {clean}")
            for key, item in values.items():
                setattr(value, key, item)
            value.updated_at = datetime.now(timezone.utc)
            session.flush()
            return value

    @staticmethod
    def normalize_username(value: str) -> str:
        clean = str(value or "").strip()
        if not clean:
            raise ValueError("username is required")
        if len(clean) > 200:
            raise ValueError("username is too long")
        if any(character in clean for character in "\r\n\0"):
            raise ValueError("username contains an invalid character")
        return clean

    @staticmethod
    def _summary(value: User) -> UserSummary:
        return UserSummary(
            username=value.username,
            is_admin=value.is_admin,
            disabled=value.disabled,
        )
