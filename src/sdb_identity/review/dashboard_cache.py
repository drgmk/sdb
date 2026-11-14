"""Process-local compact queue index for a long-running review server."""

from __future__ import annotations

from threading import RLock
from typing import Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from ..models.exports import ExportDirtyTarget
from ..models.identity import Target
from ..models.samples import SampleMembershipAction
from ..selection import TargetSelection, resolve_target_selection
from ..vocabulary import INACTIVE_TARGET_STATES, review_priority_rank
from .dashboard import (
    compact_review_dashboard_row,
    review_dashboard_report,
    review_dashboard_summary,
)


_BUILD_CHUNK_SIZE = 500
_INCREMENTAL_REFRESH_LIMIT = 100


class ReviewDashboardCache:
    """Cache compact queue rows and refresh targets named by dirty events.

    Detailed fitting and photometry state is constructed in bounded chunks and
    discarded immediately. Operator writes refresh affected rows directly;
    writes from another process are discovered through the authoritative
    target dirty-event sequence instead of treating every WAL change (including
    export acknowledgements) as a reason to rebuild the entire catalogue.
    """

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
        self._lock = RLock()

    def get(self, *, detect_external_changes: bool = False) -> dict[str, object]:
        with self._lock:
            if self._report is None:
                self._report = self._build()
                self._change_state = self._database_change_state()
            elif detect_external_changes:
                self._refresh_external_changes()
            return self._report

    def invalidate(self) -> None:
        with self._lock:
            self._report = None
            self._change_state = None

    def refresh_related(
        self,
        *,
        target_references: Iterable[str] = (),
        detection_ids: Iterable[int] = (),
        measurement_ids: Iterable[int] = (),
    ) -> None:
        """Refresh compact rows touched by a successful operator write."""

        with self._lock:
            if self._report is None:
                return
            references = {str(value) for value in target_references if value}
            selected_detections = {int(value) for value in detection_ids}
            selected_measurements = {int(value) for value in measurement_ids}
            for row in self._report["rows"]:
                if any(
                    int(detection["detection_id"]) in selected_detections
                    or bool(
                        set(int(value) for value in detection["measurement_ids"])
                        & selected_measurements
                    )
                    for detection in row["detections"]
                ):
                    references.add(str(row["sdbid"]))
            for reference in sorted(references):
                self._refresh_target(reference)
            self._change_state = self._database_change_state()

    def _refresh_target(self, reference: str) -> None:
        if self._report is None:
            return
        refreshed = review_dashboard_report(
            self.session_factory,
            target_reference=reference,
            catalog_providers=self.catalog_providers,
        )
        new_row = (
            compact_review_dashboard_row(refreshed["rows"][0])
            if refreshed["rows"] else None
        )
        refreshed_sdbid = (
            reference if new_row is None else str(new_row["sdbid"])
        )
        old_rows = list(self._report["rows"])
        old_index = next((
            index for index, row in enumerate(old_rows)
            if row["sdbid"] == refreshed_sdbid
        ), None)
        include = new_row is not None and (
            (self.all_targets and new_row["state"] not in INACTIVE_TARGET_STATES)
            or (self.sample is not None and old_index is not None)
        )
        if old_index is not None:
            if include:
                old_rows[old_index] = new_row
            else:
                old_rows.pop(old_index)
        elif include:
            old_rows.append(new_row)
        old_rows.sort(key=lambda row: (
            -review_priority_rank(str(row["priority"])), str(row["sdbid"]),
        ))
        selection = {
            **self._report["selection"],
            "selected_sdbids": [str(row["sdbid"]) for row in old_rows],
        }
        self._report = {
            **self._report,
            "selection": selection,
            "rows": old_rows,
            "summary": review_dashboard_summary(old_rows),
        }

    def _build(self) -> dict[str, object]:
        selection = resolve_target_selection(
            self.session_factory,
            sample=self.sample,
            all_targets=self.all_targets,
        )
        rows = []
        notes = None
        for start in range(0, len(selection.target_ids), _BUILD_CHUNK_SIZE):
            chunk = TargetSelection(
                kind=selection.kind,
                value=selection.value,
                target_ids=selection.target_ids[
                    start:start + _BUILD_CHUNK_SIZE
                ],
                sdbids=selection.sdbids[start:start + _BUILD_CHUNK_SIZE],
            )
            report = review_dashboard_report(
                self.session_factory,
                catalog_providers=self.catalog_providers,
                selection=chunk,
            )
            rows.extend(
                compact_review_dashboard_row(row) for row in report["rows"]
            )
            notes = report["notes"]
        rows.sort(key=lambda row: (
            -review_priority_rank(str(row["priority"])), str(row["sdbid"]),
        ))
        return {
            "selection": selection.as_dict(),
            "summary": review_dashboard_summary(rows),
            "rows": rows,
            "notes": notes or [],
        }

    def _refresh_external_changes(self) -> None:
        current = self._database_change_state()
        previous = self._change_state
        if current == previous:
            return
        if previous is None:
            self._report = self._build()
            self._change_state = current
            return
        previous_dirty, previous_membership, previous_target = previous
        _current_dirty, current_membership, current_target = current
        if self.sample is not None and current_membership != previous_membership:
            self._report = self._build()
            self._change_state = current
            return
        with self.session_factory() as session:
            changed_ids = set(session.scalars(
                select(ExportDirtyTarget.target_id)
                .where(ExportDirtyTarget.id > previous_dirty)
                .distinct()
            ))
            references = list(session.scalars(
                select(Target.sdbid).where(Target.id.in_(changed_ids))
            )) if changed_ids else []
        if (
            (current_target != previous_target and not references)
            or len(references) > _INCREMENTAL_REFRESH_LIMIT
        ):
            self._report = self._build()
        else:
            for reference in sorted(references):
                self._refresh_target(reference)
        self._change_state = self._database_change_state()

    def _database_change_state(self) -> tuple[int, int, int]:
        with self.session_factory() as session:
            return (
                int(session.scalar(select(func.max(ExportDirtyTarget.id))) or 0),
                int(session.scalar(
                    select(func.max(SampleMembershipAction.id))
                ) or 0),
                int(session.scalar(select(func.max(Target.id))) or 0),
            )
