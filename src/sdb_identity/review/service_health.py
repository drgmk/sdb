"""The latest operator-requested service check for this review process."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from threading import Lock, Thread

from ..config import SdbConfig
from ..service_health import ServiceCheck, check_services


@dataclass(frozen=True)
class ServiceHealthSnapshot:
    running: bool = False
    checked_at: str | None = None
    checks: tuple[ServiceCheck, ...] = ()
    error: str | None = None


class ReviewServiceHealth:
    """Run at most one check at a time, retaining the last finished report."""

    def __init__(self, config: SdbConfig):
        self._config = config
        self._lock = Lock()
        self._state = ServiceHealthSnapshot()

    def snapshot(self) -> ServiceHealthSnapshot:
        with self._lock:
            return self._state

    def start(self) -> ServiceHealthSnapshot:
        with self._lock:
            if not self._state.running:
                self._state = replace(self._state, running=True, error=None)
                try:
                    Thread(
                        target=self._run, name="sdb-service-health", daemon=True,
                    ).start()
                except RuntimeError as error:
                    self._state = replace(self._state, running=False, error=str(error))
            return self._state

    def _run(self) -> None:
        try:
            checks = check_services(self._config)
        except Exception as error:
            with self._lock:
                self._state = replace(
                    self._state, running=False, error=str(error) or type(error).__name__,
                )
        else:
            with self._lock:
                self._state = ServiceHealthSnapshot(
                    checked_at=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                    checks=checks,
                )
