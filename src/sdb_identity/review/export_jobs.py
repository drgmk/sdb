"""Small in-process queue for review-triggered package exports."""

from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from uuid import uuid4


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class ReviewExportJob:
    id: str
    target: str
    actor: str
    status: str
    created_at: str
    started_at: str | None = None
    completed_at: str | None = None
    summary: dict[str, object] | None = None
    error: str | None = None

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


class ReviewExportQueue:
    """Run one package export at a time without blocking the HTTP event loop."""

    def __init__(self, service: object, output_dir: str | Path, *, limit: int = 100):
        self.service = service
        self.output_dir = Path(output_dir).expanduser().resolve()
        self.limit = max(10, int(limit))
        self._jobs: OrderedDict[str, ReviewExportJob] = OrderedDict()
        self._lock = RLock()
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="sdb-review-export",
        )

    def submit(self, target: str, *, actor: str = "") -> ReviewExportJob:
        target = str(target or "").strip()
        if not target:
            raise ValueError("target is required")
        with self._lock:
            for job in reversed(tuple(self._jobs.values())):
                if job.target == target and job.status in {"queued", "running"}:
                    return self._copy(job)
            job = ReviewExportJob(
                id=uuid4().hex,
                target=target,
                actor=str(actor or "").strip(),
                status="queued",
                created_at=_now(),
            )
            self._jobs[job.id] = job
            self._prune()
            self._executor.submit(self._run, job.id)
            return self._copy(job)

    def get(self, job_id: str) -> ReviewExportJob:
        with self._lock:
            try:
                return self._copy(self._jobs[str(job_id)])
            except KeyError as error:
                raise KeyError("export job not found") from error

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=False)

    def _run(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs[job_id]
            job.status = "running"
            job.started_at = _now()
            target = job.target
        try:
            summary = self.service.export(
                self.output_dir, target_reference=target,
            )
            value = asdict(summary)
            if int(value.get("failed") or 0):
                raise RuntimeError("one or more fitting inputs failed to export")
        except Exception as error:  # queue boundary must retain failures for the UI
            with self._lock:
                job = self._jobs[job_id]
                job.status = "failed"
                job.error = str(error)
                job.completed_at = _now()
            return
        with self._lock:
            job = self._jobs[job_id]
            job.status = "completed"
            job.summary = value
            job.completed_at = _now()

    def _prune(self) -> None:
        while len(self._jobs) > self.limit:
            key, job = next(iter(self._jobs.items()))
            if job.status in {"queued", "running"}:
                break
            self._jobs.pop(key)

    @staticmethod
    def _copy(job: ReviewExportJob) -> ReviewExportJob:
        return ReviewExportJob(**job.as_dict())
