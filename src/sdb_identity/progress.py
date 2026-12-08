from __future__ import annotations

import sys
import json
import os
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Event, Lock, Thread
from time import monotonic
from typing import TypeVar

T = TypeVar("T")


class _Activity:
    def __init__(self):
        self._lock = Lock()
        self._active: dict[str, int] = {}
        self._last: str | None = None

    @contextmanager
    def request(self, endpoint: str):
        with self._lock:
            self._last = endpoint
            self._active[endpoint] = self._active.get(endpoint, 0) + 1
        try:
            yield
        finally:
            with self._lock:
                if self._active[endpoint] == 1:
                    del self._active[endpoint]
                else:
                    self._active[endpoint] -= 1

    def request_status(self) -> str:
        with self._lock:
            active = ", ".join(
                f"{endpoint} ({count} requests)" if count > 1 else endpoint
                for endpoint, count in self._active.items()
            )
            if active:
                return f" · waiting on {active}"
            if self._last:
                return f" · last endpoint: {self._last}"
            return ""


_activity: ContextVar[_Activity | None] = ContextVar("sdb_progress_activity", default=None)


@contextmanager
def remote_request(endpoint: str):
    """Report the actual endpoint in use by a monitored operation."""
    activity = _activity.get()
    if activity is None:
        yield
    else:
        with activity.request(endpoint):
            yield


@dataclass(frozen=True)
class ProgressReporter:
    """Small user-facing progress wrapper for long-running CLI loops.

    By default progress is interactive-only: bars are written to stderr when
    stderr is a TTY, and are otherwise disabled so JSON/stdout consumers and
    tests remain clean. CLI callers may force progress when auto-detection is
    too conservative, for example through `conda run`.
    """

    enabled: bool = False
    event_path: str | None = None
    heartbeat_seconds: float = 30

    @classmethod
    def for_cli(cls, *, quiet: bool = False, force: bool = False) -> "ProgressReporter":
        return cls(
            enabled=not quiet and (force or sys.stderr.isatty()),
            event_path=os.environ.get("SDB_PROGRESS_FILE") or None,
        )

    def iter(
        self,
        values: Iterable[T],
        *,
        desc: str,
        total: int | None = None,
        unit: str = "it",
    ) -> Iterator[T]:
        self._event(desc, current=0, total=total, unit=unit)
        if total == 0:
            yield from values
            return
        displayed = values
        if self.enabled:
            try:
                from tqdm import tqdm
            except ImportError:
                pass
            else:
                displayed = tqdm(
                    values,
                    desc=desc,
                    total=total,
                    unit=unit,
                    leave=True,
                    file=sys.stderr,
                )
        for current, value in enumerate(displayed, start=1):
            yield value
            self._event(desc, current=current, total=total, unit=unit)

    def step(self, message: str) -> None:
        self._message(message, current=None, total=None, unit=None)

    @contextmanager
    def activity(
        self, message: str, *, announce: bool = True,
        current: int | None = None, total: int | None = None, unit: str | None = None,
    ):
        """Keep reporting a slow step without imposing a deadline."""
        if not self.enabled and self.event_path is None:
            yield
            return

        def emit(text: str):
            self._message(text, current=current, total=total, unit=unit)

        activity = _Activity()
        finished = Event()
        started = monotonic()
        if announce:
            emit(message)

        def heartbeat():
            while not finished.wait(self.heartbeat_seconds):
                elapsed = int(monotonic() - started)
                duration = f"{elapsed}s" if elapsed < 60 else f"{elapsed // 60}m {elapsed % 60:02}s"
                emit(f"{message} · still working ({duration}){activity.request_status()}")

        token = _activity.set(activity)
        thread = Thread(target=heartbeat, daemon=True, name="sdb-progress")
        try:
            thread.start()
            try:
                yield
            finally:
                finished.set()
                thread.join()
        finally:
            _activity.reset(token)

    def terminal_message(self, message: str) -> None:
        """Write a human-readable message to stderr without creating a progress event."""
        if self.enabled:
            try:
                from tqdm import tqdm
            except ImportError:
                print(message, file=sys.stderr, flush=True)
            else:
                tqdm.write(message, file=sys.stderr)
                sys.stderr.flush()

    def _message(
        self, message: str, *, current: int | None, total: int | None, unit: str | None,
    ) -> None:
        self.terminal_message(message)
        self._event(message, current=current, total=total, unit=unit)

    def _event(
        self,
        description: str,
        *,
        current: int | None,
        total: int | None,
        unit: str | None,
    ) -> None:
        """Append one machine-readable event for an interested parent process."""

        if self.event_path is None:
            return
        payload = {
            "description": str(description),
            "current": current,
            "total": total,
            "unit": unit,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        line = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
        descriptor = os.open(
            self.event_path,
            os.O_WRONLY | os.O_APPEND | os.O_CREAT,
            0o600,
        )
        try:
            os.write(descriptor, line)
        finally:
            os.close(descriptor)


NULL_PROGRESS = ProgressReporter(False)
