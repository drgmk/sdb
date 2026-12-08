"""Background snapshots of the review queue for a long-running server."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from threading import Lock, Thread
from time import monotonic
from typing import Iterable

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from ..models.exports import ExportDirtyTarget
from ..models.identity import Target
from ..models.samples import Sample, SampleMembershipAction
from ..selection import TargetSelection, resolve_target_selection
from ..vocabulary import INACTIVE_TARGET_STATES, review_priority_rank
from .dashboard import (
    compact_review_dashboard_row,
    review_dashboard_report,
    review_dashboard_summary,
)


_BUILD_CHUNK_SIZE = 500
_INCREMENTAL_REFRESH_LIMIT = 100
_RETRY_DELAY = 10
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class QueueSnapshot:
    report: dict[str, object] | None
    state: str
    version: int
    processed: int
    total: int

    def status(self) -> dict[str, object]:
        return {
            "state": self.state, "version": self.version,
            "processed": self.processed, "total": self.total,
        }


class ReviewDashboardCache:
    """Publish complete snapshots without blocking readers or decision writes."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        sample: str | None,
        all_targets: bool,
        catalog_providers: tuple[str, ...] | None,
    ) -> None:
        self.session_factory = session_factory
        self.sample = sample
        self.all_targets = all_targets
        self.catalog_providers = catalog_providers
        self._report: dict[str, object] | None = None
        self._change_state: tuple[int, int, int] | None = None
        self._lock = Lock()
        self._worker: Thread | None = None
        self._closed = False
        self._rebuild = False
        self._pending: set[str] = set()
        self._version = 0
        self._processed = self._total = 0
        self._retry_at = 0.0

    def snapshot(self) -> QueueSnapshot:
        """Read the last complete queue without checking or rebuilding it."""
        with self._lock:
            return self._snapshot_locked()

    def request_refresh(self) -> QueueSnapshot:
        """Check for changes, starting at most one worker, without waiting."""
        with self._lock:
            if self._worker is not None or self._closed:
                return self._snapshot_locked()
            if self._report is None or self._rebuild or self._pending:
                self._start_locked()
                return self._snapshot_locked()
        current = self._database_change_state()
        with self._lock:
            if current != self._change_state:
                self._start_locked()
            return self._snapshot_locked()

    def _snapshot_locked(self) -> QueueSnapshot:
        if self._worker is not None:
            state = "building" if self._report is None else "refreshing"
        elif self._retry_at:
            state = "error"
        else:
            state = "building" if self._report is None else "ready"
        return QueueSnapshot(
            self._report, state, self._version, self._processed, self._total,
        )

    def invalidate(self) -> None:
        with self._lock:
            self._rebuild = True
            if self._report is not None:
                self._start_locked()

    def refresh_related(
        self,
        *,
        target_references: Iterable[str] = (),
        detection_ids: Iterable[int] = (),
        measurement_ids: Iterable[int] = (),
    ) -> None:
        """Enqueue rows touched by a successful operator write."""
        references = {str(value) for value in target_references if value}
        selected_detections = set(detection_ids)
        selected_measurements = set(measurement_ids)
        with self._lock:
            report = self._report
            if report is None and self._worker is None:
                return  # The first build will see the write.
        if report is not None and (selected_detections or selected_measurements):
            for row in report["rows"]:
                if any(
                    detection["detection_id"] in selected_detections
                    or not selected_measurements.isdisjoint(detection["measurement_ids"])
                    for detection in row["detections"]
                ):
                    references.add(str(row["sdbid"]))
        with self._lock:
            if report is not self._report or (report is None and (
                selected_detections or selected_measurements
            )):
                # The dependency lookup didn't use the snapshot being built.
                self._rebuild = True
            self._pending.update(references)
            self._start_locked()

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def _start_locked(self) -> None:
        if self._worker is not None or self._closed or monotonic() < self._retry_at:
            return
        self._processed = self._total = 0
        self._worker = Thread(target=self._refresh, name="sdb-review-queue", daemon=True)
        self._worker.start()

    def _refresh(self) -> None:
        while True:
            with self._lock:
                report, previous = self._report, self._change_state
                rebuild, references = self._rebuild, self._pending
                self._rebuild, self._pending = False, set()
                self._processed = self._total = 0
            try:
                # Capture before computing: later writes must remain visible
                # to the next pass even if they land during this build.
                current = self._database_change_state()
                selection = (
                    None if rebuild or previous is None or report is None
                    else self._changed_selection(previous, current, references, report)
                )
                if selection is None:
                    selection = resolve_target_selection(
                        self.session_factory, sample=self.sample,
                        all_targets=self.all_targets,
                    )
                    result = self._build(selection)
                else:
                    result = self._update(report, selection)
            except Exception:
                _LOG.exception("Could not refresh the review queue")
                with self._lock:
                    self._rebuild |= rebuild
                    self._pending.update(references)
                    self._retry_at = monotonic() + _RETRY_DELAY
                    self._worker = None
                return
            with self._lock:
                if result is not None and not self._closed:
                    self._report, self._change_state = result, current
                    self._version += 1
                    self._retry_at = 0.0
                if self._closed or not (self._rebuild or self._pending):
                    self._worker = None
                    return

    def _build(self, selection: TargetSelection) -> dict[str, object] | None:
        rows, notes = [], []
        with self._lock:
            self._total = len(selection.target_ids)
        for start in range(0, len(selection.target_ids), _BUILD_CHUNK_SIZE):
            with self._lock:
                if self._closed:
                    return None
            chunk = TargetSelection(
                selection.kind, selection.value,
                selection.target_ids[start:start + _BUILD_CHUNK_SIZE],
                selection.sdbids[start:start + _BUILD_CHUNK_SIZE],
            )
            report = self._project(chunk)
            rows.extend(compact_review_dashboard_row(row) for row in report["rows"])
            notes = report["notes"]
            with self._lock:
                self._processed = start + len(chunk.target_ids)
        return self._report_with_rows(selection.as_dict(), notes, rows)

    def _update(
        self, report: dict[str, object], selection: TargetSelection,
    ) -> dict[str, object]:
        if not selection.target_ids:
            return report
        with self._lock:
            self._total = len(selection.target_ids)
        changed = self._project(selection)
        updated_ids = set(selection.target_ids)
        rows = [
            row for row in report["rows"] if row["target_id"] not in updated_ids
        ]
        rows.extend(
            compact_review_dashboard_row(row) for row in changed["rows"]
            if not self.all_targets or row["state"] not in INACTIVE_TARGET_STATES
        )
        with self._lock:
            self._processed = len(selection.target_ids)
        return self._report_with_rows(report["selection"], report["notes"], rows)

    def _project(self, selection: TargetSelection) -> dict[str, object]:
        return review_dashboard_report(
            self.session_factory, selection=selection,
            catalog_providers=self.catalog_providers,
        )

    @staticmethod
    def _report_with_rows(selection, notes, rows) -> dict[str, object]:
        rows.sort(key=lambda row: (
            -review_priority_rank(str(row["priority"])), str(row["sdbid"]),
        ))
        return {
            "selection": {
                **selection, "selected_sdbids": sorted(str(row["sdbid"]) for row in rows),
            },
            "summary": review_dashboard_summary(rows), "rows": rows, "notes": notes,
        }

    def _changed_selection(
        self, previous: tuple[int, int, int], current: tuple[int, int, int],
        references: set[str], report: dict[str, object],
    ) -> TargetSelection | None:
        if (
            previous[1] != current[1] or current[2] < previous[2]
            or current[0] < previous[0] or len(references) > _INCREMENTAL_REFRESH_LIMIT
        ):
            return None
        with self.session_factory() as session:
            dirty_ids = set(session.scalars(
                select(ExportDirtyTarget.target_id)
                .where(ExportDirtyTarget.id > previous[0], ExportDirtyTarget.id <= current[0])
                .distinct().limit(_INCREMENTAL_REFRESH_LIMIT + 1)
            )) if current[0] != previous[0] else set()
            if len(dirty_ids) > _INCREMENTAL_REFRESH_LIMIT:
                return None
            targets = list(session.execute(
                select(Target.id, Target.sdbid)
                .where(or_(
                    Target.id.in_(dirty_ids), Target.sdbid.in_(references),
                    Target.id > previous[2],
                ))
                .order_by(Target.sdbid)
                .limit(_INCREMENTAL_REFRESH_LIMIT + 1)
            )) if dirty_ids or references or current[2] > previous[2] else []
        if len(targets) > _INCREMENTAL_REFRESH_LIMIT:
            return None
        if self.sample is not None:
            member_ids = {row["target_id"] for row in report["rows"]}
            targets = [(target_id, sdbid) for target_id, sdbid in targets if target_id in member_ids]
        return TargetSelection(
            "sample" if self.sample is not None else "all", self.sample,
            tuple(target_id for target_id, _ in targets),
            tuple(sdbid for _, sdbid in targets),
        )

    def _database_change_state(self) -> tuple[int, int, int]:
        with self.session_factory() as session:
            return (
                int(session.scalar(select(func.max(ExportDirtyTarget.id))) or 0),
                int(session.scalar(
                    select(func.max(SampleMembershipAction.id))
                    .join(Sample, Sample.id == SampleMembershipAction.sample_id)
                    .where(Sample.name == self.sample)
                ) or 0)
                if self.sample is not None else 0,
                int(session.scalar(select(func.max(Target.id))) or 0),
            )
