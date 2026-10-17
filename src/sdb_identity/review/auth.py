"""Trusted-proxy authentication for the review web application."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ReviewPrincipal:
    username: str
    groups: frozenset[str]


class ReviewAuthorizer:
    """Resolve an administrator supplied by a loopback reverse proxy."""

    def __init__(
        self,
        *,
        user_header: str,
        group_file: str | Path,
        admin_group: str = "admin",
    ) -> None:
        self.user_header = str(user_header).strip()
        self.group_file = Path(group_file).expanduser().resolve()
        self.admin_group = str(admin_group).strip()
        if not self.user_header:
            raise ValueError("review authentication requires a user header")
        if not self.admin_group:
            raise ValueError("review authentication requires an admin group")
        if not self.group_file.is_file():
            raise ValueError(
                f"review authentication group file does not exist: {self.group_file}"
            )
        self._stamp: tuple[int, int] | None = None
        self._groups: dict[str, frozenset[str]] = {}

    def principal(self, headers: object) -> ReviewPrincipal:
        username = str(headers.get(self.user_header, "")).strip()
        if not username:
            raise PermissionError("authentication is required")
        if any(character in username for character in "\r\n\0"):
            raise PermissionError("invalid authenticated username")
        groups = self._groups_for(username)
        if self.admin_group not in groups:
            raise PermissionError("administrator access is required")
        return ReviewPrincipal(username=username, groups=groups)

    def _groups_for(self, username: str) -> frozenset[str]:
        stat = self.group_file.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        if stamp != self._stamp:
            self._groups = parse_htgroup(
                self.group_file.read_text(encoding="utf-8")
            )
            self._stamp = stamp
        return frozenset(
            group for group, members in self._groups.items()
            if username in members
        )


def parse_htgroup(text: str) -> dict[str, frozenset[str]]:
    groups: dict[str, set[str]] = {}
    for line_number, raw in enumerate(str(text).splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        group, separator, members = line.partition(":")
        group = group.strip()
        if not separator or not group:
            raise ValueError(f"invalid group file line {line_number}")
        groups.setdefault(group, set()).update(members.split())
    return {group: frozenset(members) for group, members in groups.items()}


def normalize_base_path(value: str | None) -> str:
    path = str(value or "").strip()
    if not path or path == "/":
        return ""
    if not path.startswith("/"):
        path = "/" + path
    return path.rstrip("/")
