"""Transport-independent target workspace projection for review clients."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote, urlencode

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..photometry.readiness import assignment_readiness_report
from ..fitting_groups import fitting_group_report
from ..hierarchy.system_context import HierarchySystemContextService
from ..identity_duplicates import target_duplicate_reviews
from ..targets import resolve_target
from ..spectra import SpectralService, spitzer_discovery_status
from ..spectra.readiness import spectral_readiness_by_target
from ..models.catalogs import IrasSourceFamily, RawCatalogRow
from ..vocabulary import review_priority_rank
from .dashboard import target_display_names


DEFAULT_QUEUE_VIEW = "decisions"
QUEUE_VIEWS = {
    "decisions": "Needs a decision",
    "ambiguities": "Other catalog ambiguities",
    "coverage": "Coverage gaps",
    "actionable": "All flagged",
    "all": "All targets",
    "clean": "Clean",
}


@dataclass(frozen=True)
class TargetWorkspace:
    sdbid: str
    display_name: str | None
    readiness: dict[str, object]
    fitting_graph: dict[str, object]
    system_context: dict[str, object]
    raw_row_detections: dict[int, int]
    navigation: dict[str, object] | None
    queue_back_url: str
    simbad_main_ids: dict[str, str]
    catalog_coverage: tuple[dict[str, object], ...]
    target_position: dict[str, object]
    catalog_update_available: bool
    nearby_import_available: bool
    possible_duplicates: tuple[dict[str, object], ...]
    spectral_product_count: int
    spectral_candidate_count: int
    spectral_review: tuple[dict[str, object], ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "sdbid": self.sdbid,
            "display_name": self.display_name,
            "readiness": self.readiness,
            "fitting_graph": self.fitting_graph,
            "system_context": self.system_context,
            "raw_row_detections": self.raw_row_detections,
            "navigation": self.navigation,
            "simbad_main_ids": self.simbad_main_ids,
            "catalog_coverage": list(self.catalog_coverage),
            "target_position": self.target_position,
            "possible_duplicates": list(self.possible_duplicates),
            "spectral_product_count": self.spectral_product_count,
            "spectral_candidate_count": self.spectral_candidate_count,
            "spectral_review": list(self.spectral_review),
            "capabilities": {
                "catalog_update": self.catalog_update_available,
                "nearby_import": self.nearby_import_available,
            },
        }


def build_target_workspace(
    session_factory: sessionmaker[Session],
    sdbid: str,
    *,
    filters: dict[str, str] | None = None,
    position: int | None = None,
    catalog_coverage_providers: tuple[str, ...] | None = None,
    catalog_update_available: bool = False,
    nearby_import_available: bool = False,
    queue_report: dict[str, object] | None = None,
) -> TargetWorkspace:
    filters = filters or {}
    graph = fitting_group_report(
        session_factory,
        target_reference=sdbid,
    )
    readiness = assignment_readiness_report(session_factory, graph=graph)
    system_context = HierarchySystemContextService(
        session_factory,
    ).system_context(
        sdbid,
        catalog_providers=catalog_coverage_providers,
    )
    simbad_main_ids = dict(system_context.get("simbad_main_id_by_target", {}))
    for relative in system_context.get("simbad_relative_preview", []):
        if (
            relative.get("action") != "context_only"
            and relative.get("matched_sdbid")
            and relative.get("main_id")
        ):
            simbad_main_ids.setdefault(
                str(relative["matched_sdbid"]),
                str(relative["main_id"]),
            )

    navigation = None
    if queue_report is not None:
        navigation = queue_navigation(
            queue_report,
            sdbid,
            filters,
            position,
        )
    with session_factory() as session:
        requested = resolve_target(session, sdbid)
        if requested is None:
            raise KeyError(f"target not found: {sdbid}")
        duplicate_rows = tuple(
            target_duplicate_reviews(session, [requested.id]).get(
                requested.id, []
            )
        )
        requested_target_id = requested.id
    display_name = target_display_names(
        session_factory, {requested_target_id},
    ).get(requested_target_id) or simbad_main_ids.get(sdbid)
    spectral_review = tuple(
        spectral_readiness_by_target(
            session_factory, {requested_target_id},
        ).get(requested_target_id, [])
    )
    spitzer_discovery = spitzer_discovery_status(session_factory, sdbid)
    return TargetWorkspace(
        sdbid=sdbid,
        display_name=display_name,
        readiness=readiness,
        fitting_graph=graph,
        system_context=system_context,
        raw_row_detections=raw_row_detection_map(session_factory, graph),
        navigation=navigation,
        queue_back_url=f"/{queue_query(filters)}",
        simbad_main_ids=simbad_main_ids,
        catalog_coverage=tuple(
            system_context.get("catalog_coverage_by_target", [])
        ),
        target_position=dict(system_context["target"]),
        catalog_update_available=catalog_update_available,
        nearby_import_available=nearby_import_available,
        possible_duplicates=duplicate_rows,
        spectral_product_count=SpectralService(
            session_factory, ".",
        ).count(sdbid),
        spectral_candidate_count=(
            0 if spitzer_discovery is None
            else int(spitzer_discovery["candidate_count"])
        ),
        spectral_review=spectral_review,
    )


def queue_filters(**values: str) -> dict[str, str]:
    return {
        key: str(value or "").strip()
        for key, value in values.items()
        if str(value or "").strip()
    }


def filtered_queue_rows(
    report: dict[str, object],
    filters: dict[str, str],
) -> list[dict[str, object]]:
    rows = queue_view_rows(report, filters.get("view", DEFAULT_QUEUE_VIEW))
    for key in ("priority", "role", "classification"):
        if key in filters:
            rows = [row for row in rows if str(row[key]) == filters[key]]
    if "provider" in filters:
        rows = [
            row
            for row in rows
            if any(
                str(value["provider"]) == filters["provider"]
                for value in row["providers"]
            )
        ]
    if "search" in filters:
        needle = filters["search"].casefold()
        rows = [
            row
            for row in rows
            if needle
            in " ".join(
                [
                    str(row["sdbid"]),
                    str(row.get("display_name") or ""),
                    str(row["recommended_action"]),
                    str(row["classification"]),
                    *(str(value["provider"]) for value in row["providers"]),
                    *(
                        str(band)
                        for value in row["providers"]
                        for band in value["bands"]
                    ),
                ]
            ).casefold()
        ]
    return rows


def queue_view_rows(
    report: dict[str, object], view: str,
) -> list[dict[str, object]]:
    rows = report["rows"]
    if view == "actionable":
        return [row for row in rows if row["priority"] != "none"]
    if view == "clean":
        return [row for row in rows if row["priority"] == "none"]
    if view == "all":
        return list(rows)
    visible = []
    for row in rows:
        action = row["review_actions"].get(view)
        if action is not None:
            classification, priority, recommended_action = action
            visible.append({
                **row, "classification": classification, "priority": priority,
                "recommended_action": recommended_action,
            })
    return sorted(visible, key=lambda row: (
        -review_priority_rank(str(row["priority"])), str(row["sdbid"]),
    ))


def queue_query(filters: dict[str, str], position: int | None = None) -> str:
    values: dict[str, object] = dict(filters)
    if position is not None:
        values["position"] = position
    encoded = urlencode(values)
    return "" if not encoded else f"?{encoded}"


def queue_navigation(
    report: dict[str, object],
    sdbid: str,
    filters: dict[str, str],
    requested_position: int | None,
) -> dict[str, object]:
    rows = filtered_queue_rows(report, filters)
    current_index = next(
        (index for index, row in enumerate(rows) if row["sdbid"] == sdbid),
        None,
    )
    current_present = current_index is not None
    if current_index is None:
        cursor = max(0, int(requested_position or 0))
        previous_index = min(cursor - 1, len(rows) - 1)
        next_index = cursor if cursor < len(rows) else None
    else:
        previous_index = current_index - 1
        next_index = (
            current_index + 1 if current_index + 1 < len(rows) else None
        )

    def target_url(index: int | None) -> str | None:
        if index is None or index < 0 or index >= len(rows):
            return None
        target = str(rows[index]["sdbid"])
        return f"/target/{quote(target)}{queue_query(filters, index)}"

    display_position = (
        current_index + 1
        if current_index is not None
        else min(max(int(requested_position or 0), 0) + 1, len(rows))
    )
    return {
        "filters": filters,
        "back_url": f"/{queue_query(filters)}",
        "previous_url": target_url(previous_index),
        "next_url": target_url(next_index),
        "position": display_position,
        "count": len(rows),
        "current_present": current_present,
    }


def raw_row_detection_map(
    session_factory: sessionmaker[Session],
    graph: dict[str, object],
) -> dict[int, int]:
    detection_ids = {
        int(row["detection_id"]) for row in graph["measurements"]
    }
    if not detection_ids:
        return {}
    with session_factory() as session:
        family_representative = {
            detection_id: min(
                family.psc_detection_id, family.fsc_detection_id,
            )
            for family in session.scalars(select(IrasSourceFamily).where(
                (IrasSourceFamily.psc_detection_id.in_(detection_ids))
                | (IrasSourceFamily.fsc_detection_id.in_(detection_ids))
            ))
            for detection_id in (
                family.psc_detection_id, family.fsc_detection_id,
            )
        }
        return {
            int(raw_row_id): int(family_representative.get(
                detection_id, detection_id,
            ))
            for raw_row_id, detection_id in session.execute(
                select(RawCatalogRow.id, RawCatalogRow.detection_id).where(
                    RawCatalogRow.detection_id.in_(detection_ids)
                )
            )
        }
