from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..catalogs.associations import resolved_ambiguous_catalog_results
from ..catalogs.results import effective_catalog_results
from ..photometry.readiness import assignment_readiness_report
from ..fitting_groups import fitting_group_report
from ..identity_duplicates import target_duplicate_reviews
from ..spectra.readiness import spectral_readiness_by_target
from ..models.identity import ExternalIdentifier
from ..selection import TargetSelection
from ..vocabulary import (
    INACTIVE_TARGET_STATES,
    PROVIDER_FAILURE_STATUSES,
    PROVIDER_REVIEW_STATUSES,
    ReviewPriority,
    review_priority_rank,
)


def review_dashboard_report(
    session_factory: sessionmaker[Session], *,
    target_reference: str | int | None = None,
    sample: str | None = None,
    all_targets: bool = False,
    catalog_providers: Iterable[str] | None = None,
    selection: TargetSelection | None = None,
) -> dict[str, object]:
    """Summarize selected targets from current stored review state.

    This deliberately avoids recomputing the expensive positional/identifier
    proposal engine for the full sample. The target workspace still computes
    that richer evidence for one system when it is opened.
    """
    graph = fitting_group_report(
        session_factory,
        target_reference=target_reference,
        sample=sample,
        all_targets=all_targets,
        selection=selection,
    )
    scope_report = assignment_readiness_report(
        session_factory, sample=sample, graph=graph,
    )
    scope_by_target = {
        int(row["target_id"]): row for row in scope_report["rows"]
    }
    selected_targets = {
        int(row["target_id"]): row
        for row in graph["targets"]
        if row["selected"]
    }
    selected_ids = set(selected_targets)
    display_names = target_display_names(session_factory, selected_ids)
    catalog_review_by_target = _catalog_review_by_target(
        session_factory,
        set(selected_targets),
        catalog_providers=catalog_providers,
    )
    spectral_review_by_target = spectral_readiness_by_target(
        session_factory, set(selected_targets),
    )
    with session_factory() as session:
        duplicate_review_by_target = target_duplicate_reviews(
            session, selected_targets,
        )
    measurements_by_target: dict[int, dict[int, dict[str, object]]] = defaultdict(dict)
    for measurement in graph["measurements"]:
        relevant_target_ids = set(measurement.get("encounter_target_ids") or [])
        relevant_target_ids.update(
            int(row["target_id"])
            for row in measurement.get("assignments") or []
        )
        if measurement.get("origin_target_id") is not None:
            relevant_target_ids.add(int(measurement["origin_target_id"]))
        for target_id in relevant_target_ids & selected_ids:
            measurements_by_target[target_id][int(measurement["measurement_id"])] = (
                measurement
            )

    rows = []
    for target_id, target in selected_targets.items():
        measurements = list(measurements_by_target.get(target_id, {}).values())
        detections = _detection_rows(measurements)
        scope = scope_by_target.get(target_id)
        catalog_review = catalog_review_by_target.get(target_id, [])
        duplicate_review = duplicate_review_by_target.get(target_id, [])
        spectral_review = spectral_review_by_target.get(target_id, [])
        classification, priority, action = _target_classification(
            target, detections, scope, catalog_review, duplicate_review,
            spectral_review,
        )
        review_actions = _triage_actions(
            target, detections, scope, catalog_review, duplicate_review,
            spectral_review, measurements,
        )
        providers = _provider_summary(measurements, catalog_review)
        rows.append({
            "target_id": target_id,
            "sdbid": target["sdbid"],
            "display_name": display_names.get(target_id),
            "role": target["role"],
            "state": target["state"],
            "classification": classification,
            "priority": priority,
            "recommended_action": action,
            "review_actions": review_actions,
            "measurement_count": len(measurements),
            "included_measurement_count": sum(
                not row["fit_excluded"] for row in measurements
            ),
            "excluded_measurement_count": sum(
                row["fit_excluded"] for row in measurements
            ),
            "detection_count": len(detections),
            "assigned_detection_count": sum(
                row["assignment_state"] == "assigned" for row in detections
            ),
            "unassigned_detection_count": sum(
                row["assignment_state"] == "unassigned" for row in detections
            ),
            "mixed_detection_count": sum(
                row["assignment_state"] == "mixed_band_ownership"
                for row in detections
            ),
            "providers": providers,
            "systems": target["systems"],
            "detections": detections,
            "catalog_review": catalog_review,
            "catalog_review_count": len(catalog_review),
            "possible_duplicates": duplicate_review,
            "possible_duplicate_count": len(duplicate_review),
            "spectral_review": spectral_review,
            "spectral_review_count": len(spectral_review),
            "importable_relative_count": (
                0 if scope is None else scope["importable_relative_count"]
            ),
            "scope_classification": (
                None if scope is None else scope["classification"]
            ),
        })

    rows.sort(key=lambda row: (
        -review_priority_rank(str(row["priority"])), str(row["sdbid"]),
    ))
    return {
        "selection": graph["selection"],
        "summary": review_dashboard_summary(rows),
        "rows": rows,
        "notes": [
            "all selected targets are listed, including clean and no-photometry targets",
            "dashboard states use accepted source associations and explicit attribution exceptions",
            "open a target to compute detailed identifier, position, hierarchy, and resolution proposals",
            "configured missing, failed, and ambiguous catalog results remain actionable until resolved",
        ],
    }


def review_dashboard_summary(
    rows: Iterable[dict[str, object]],
) -> dict[str, int]:
    """Recompute queue totals from independently refreshable target rows."""

    values = list(rows)
    return {
        "target_count": len(values),
        "actionable_target_count": sum(
            row["priority"] != ReviewPriority.NONE for row in values
        ),
        "clean_target_count": sum(
            row["priority"] == ReviewPriority.NONE for row in values
        ),
        "scope_blocker_target_count": sum(
            row["scope_classification"] is not None for row in values
        ),
        "mixed_ownership_target_count": sum(
            row["mixed_detection_count"] > 0 for row in values
        ),
        "unassigned_target_count": sum(
            row["unassigned_detection_count"] > 0 for row in values
        ),
        "no_photometry_target_count": sum(
            row["detection_count"] == 0 for row in values
        ),
        "catalog_review_target_count": sum(
            _row_count(row, "catalog_review", "catalog_review_count") > 0
            for row in values
        ),
        "catalog_review_result_count": sum(
            _row_count(row, "catalog_review", "catalog_review_count")
            for row in values
        ),
        "possible_duplicate_target_count": sum(
            _row_count(
                row, "possible_duplicates", "possible_duplicate_count",
            ) > 0
            for row in values
        ),
        "spectral_review_target_count": sum(
            _row_count(row, "spectral_review", "spectral_review_count") > 0
            for row in values
        ),
        "detection_count": sum(row["detection_count"] for row in values),
        "unassigned_detection_count": sum(
            row["unassigned_detection_count"] for row in values
        ),
        "mixed_detection_count": sum(
            row["mixed_detection_count"] for row in values
        ),
    }


def compact_review_dashboard_row(
    row: dict[str, object],
) -> dict[str, object]:
    """Retain only queue fields and small decision-to-target references."""

    compact = {
        key: value for key, value in row.items()
        if key not in {
            "systems", "detections", "catalog_review",
            "possible_duplicates", "spectral_review",
        }
    }
    compact["detections"] = [
        {
            "detection_id": int(detection["detection_id"]),
            "measurement_ids": tuple(
                int(value) for value in detection["measurement_ids"]
            ),
        }
        for detection in row.get("detections", [])
    ]
    return compact


def _row_count(
    row: dict[str, object], detail_key: str, count_key: str,
) -> int:
    if count_key in row:
        return int(row[count_key])
    return len(row.get(detail_key) or [])


def _catalog_review_by_target(
    session_factory: sessionmaker[Session],
    target_ids: set[int],
    *,
    catalog_providers: Iterable[str] | None,
) -> dict[int, list[dict[str, object]]]:
    configured = (
        None
        if catalog_providers is None
        else tuple(dict.fromkeys(str(value) for value in catalog_providers))
    )
    with session_factory() as session:
        results = effective_catalog_results(
            session,
            target_ids,
            providers=configured,
        )
        component_resolutions = resolved_ambiguous_catalog_results(
            session, results,
        )
        providers_by_target: dict[int, set[str]] = defaultdict(set)
        if configured is None:
            for target_id, provider in results:
                providers_by_target[target_id].add(provider)
        else:
            for target_id in target_ids:
                providers_by_target[target_id].update(configured)
        review: dict[int, list[dict[str, object]]] = defaultdict(list)
        for target_id in sorted(target_ids):
            for provider in sorted(providers_by_target[target_id]):
                result = results.get((target_id, provider))
                if result is None:
                    review[target_id].append({
                        "provider": provider,
                        "status": "missing",
                        "error": None,
                    })
                elif (
                    result.status in PROVIDER_REVIEW_STATUSES
                    and (target_id, provider) not in component_resolutions
                ):
                    review[target_id].append({
                        "provider": provider,
                        "status": str(result.status),
                        "error": result.error,
                    })
    return dict(review)


def target_display_names(
    session_factory: sessionmaker[Session], target_ids: set[int],
) -> dict[int, str]:
    """Choose a recognizable operator label without changing target identity."""
    if not target_ids:
        return {}
    source_priority = {
        "submitted": 0,
        "simbad_metadata": 1,
        "simbad": 2,
        "gaia_dr3": 3,
        "2mass": 4,
    }
    choices: dict[int, tuple[int, int, str]] = {}
    with session_factory() as session:
        identifiers = session.scalars(
            select(ExternalIdentifier)
            .where(
                ExternalIdentifier.target_id.in_(target_ids),
                ExternalIdentifier.source != "sdb",
            )
            .order_by(ExternalIdentifier.id)
        )
        for identifier in identifiers:
            choice = (
                source_priority.get(identifier.source, 9),
                identifier.id,
                identifier.value,
            )
            current = choices.get(identifier.target_id)
            if current is None or choice < current:
                choices[identifier.target_id] = choice
    return {
        target_id: choice[2] for target_id, choice in choices.items()
    }


def _detection_rows(
    measurements: list[dict[str, object]],
) -> list[dict[str, object]]:
    grouped: dict[int, list[dict[str, object]]] = defaultdict(list)
    for measurement in measurements:
        grouped[int(measurement["detection_id"])].append(measurement)
    result = []
    for detection_id, rows in grouped.items():
        signatures = {
            tuple(sorted(
                (int(value["target_id"]), str(value["role"]))
                for value in row.get("assignments") or []
            ))
            for row in rows
        }
        assigned = [bool(signature) for signature in signatures]
        if signatures == {()}:
            assignment_state = "unassigned"
        elif len(signatures) == 1 and all(assigned):
            assignment_state = "assigned"
        else:
            assignment_state = "mixed_band_ownership"
        first = rows[0]
        result.append({
            "detection_id": detection_id,
            "provider": first["provider"],
            "source_id": first["source_id"],
            "bands": sorted({str(row["band"]) for row in rows}),
            "measurement_ids": sorted(int(row["measurement_id"]) for row in rows),
            "assignment_state": assignment_state,
            "included_band_count": sum(not row["fit_excluded"] for row in rows),
            "excluded_band_count": sum(row["fit_excluded"] for row in rows),
        })
    return sorted(result, key=lambda row: (
        str(row["provider"]), str(row["source_id"]), int(row["detection_id"]),
    ))


def _target_classification(
    target: dict[str, object],
    detections: list[dict[str, object]],
    scope: dict[str, object] | None,
    catalog_review: list[dict[str, object]],
    duplicate_review: list[dict[str, object]],
    spectral_review: list[dict[str, object]],
) -> tuple[str, str, str]:
    if duplicate_review:
        candidates = ", ".join(
            str(row["other_sdbid"] or row["other_target_id"])
            for row in duplicate_review
        )
        return (
            "possible_duplicate_target", "highest",
            f"compare with {candidates} and resolve the duplicate target",
        )
    if scope is not None:
        return (
            str(scope["classification"]),
            str(scope["priority"]),
            str(scope["recommended_action"]),
        )
    if spectral_review:
        return (
            "spectral_product_review", "high",
            str(spectral_review[0]["recommended_action"]),
        )
    incomplete = [
        row for row in catalog_review
        if row["status"] == "missing" or row["status"] in PROVIDER_FAILURE_STATUSES
    ]
    if incomplete:
        providers = ", ".join(str(row["provider"]) for row in incomplete)
        return (
            "catalog_coverage_incomplete", "high",
            f"complete or retry catalog coverage: {providers}",
        )
    ambiguous = [
        row for row in catalog_review if row["status"] == "ambiguous"
    ]
    if ambiguous:
        providers = ", ".join(str(row["provider"]) for row in ambiguous)
        return (
            "catalog_association_review", "high",
            f"review ambiguous catalog associations: {providers}",
        )
    return _photometry_classification(target, detections)


def _photometry_classification(
    target: dict[str, object], detections: list[dict[str, object]],
) -> tuple[str, str, str]:
    if any(row["assignment_state"] == "mixed_band_ownership" for row in detections):
        return (
            "mixed_band_ownership", "highest",
            "review one canonical detection whose bands have different ownership",
        )
    unassigned = [
        row for row in detections if row["assignment_state"] == "unassigned"
    ]
    if any(row["included_band_count"] for row in unassigned):
        return (
            "unassigned_photometry", "high",
            "inspect positional/identifier proposals and assign the detection",
        )
    if unassigned:
        return (
            "unassigned_excluded_photometry", "low",
            "confirm ownership for excluded contextual photometry",
        )
    if not detections:
        return (
            "no_current_photometry", "medium",
            "refresh providers or confirm that no catalog photometry is expected",
        )
    if target["state"] in INACTIVE_TARGET_STATES:
        return (
            "inactive_target", "none", "no action; target is not active",
        )
    if any(row["excluded_band_count"] for row in detections):
        return (
            "assigned_with_exclusions", "none",
            "no ownership action; exclusions remain visible for optional review",
        )
    return "assigned_clean", "none", "no ownership action required"


def _triage_actions(
    target: dict[str, object],
    detections: list[dict[str, object]],
    scope: dict[str, object] | None,
    catalog_review: list[dict[str, object]],
    duplicate_review: list[dict[str, object]],
    spectral_review: list[dict[str, object]],
    measurements: list[dict[str, object]],
) -> dict[str, tuple[str, str, str]]:
    """Expose independent reasons so one coverage gap cannot hide a decision."""
    if target["state"] in INACTIVE_TARGET_STATES:
        return {}
    actions = {}
    decisions = []
    active_detections = [
        row for row in detections if row["included_band_count"]
    ]
    ownership = _photometry_classification(target, active_detections)
    ambiguous = [row for row in catalog_review if row["status"] == "ambiguous"]
    fit_providers = {
        row["provider"] for row in measurements
        if row["fit_enabled"] and any(
            assignment["target_id"] == target["target_id"]
            for assignment in row["assignments"]
        )
    } if ambiguous else set()
    fit_ambiguities = [row for row in ambiguous if row["provider"] in fit_providers]
    other_ambiguities = [row for row in ambiguous if row["provider"] not in fit_providers]
    if duplicate_review or scope is not None or spectral_review:
        decisions.append(_target_classification(
            target, [], scope, [], duplicate_review, spectral_review,
        ))
    if ownership[0] in {"mixed_band_ownership", "unassigned_photometry"}:
        decisions.append(ownership)
    if fit_ambiguities:
        decisions.append(_target_classification(
            target, [], None, fit_ambiguities, [], [],
        ))
    if decisions:
        actions["decisions"] = max(
            decisions, key=lambda action: review_priority_rank(action[1]),
        )
    if other_ambiguities:
        actions["ambiguities"] = _target_classification(
            target, [], None, other_ambiguities, [], [],
        )
    gaps = [
        row for row in catalog_review
        if row["status"] == "missing" or row["status"] in PROVIDER_FAILURE_STATUSES
    ]
    if gaps or not detections:
        actions["coverage"] = _target_classification(
            target, [], None, gaps, [], [],
        )
    return actions


def _provider_summary(
    measurements: list[dict[str, object]],
    catalog_review: list[dict[str, object]],
) -> list[dict[str, object]]:
    result = []
    providers = {str(row["provider"]) for row in measurements}
    providers.update(str(row["provider"]) for row in catalog_review)
    review_by_provider = {
        str(row["provider"]): str(row["status"]) for row in catalog_review
    }
    for provider in sorted(providers):
        rows = [row for row in measurements if row["provider"] == provider]
        result.append({
            "provider": provider,
            "review_status": review_by_provider.get(provider),
            "measurement_count": len(rows),
            "included_count": sum(not row["fit_excluded"] for row in rows),
            "detection_count": len({int(row["detection_id"]) for row in rows}),
            "bands": sorted({str(row["band"]) for row in rows}),
        })
    return result
