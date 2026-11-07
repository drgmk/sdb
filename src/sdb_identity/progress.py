from __future__ import annotations

import sys
import json
import os
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TypeVar

T = TypeVar("T")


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
        if self.enabled:
            sys.stderr.write(f"{message}\n")
            sys.stderr.flush()
        self._event(message, current=None, total=None, unit=None)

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
