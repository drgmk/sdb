from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..models.spectra import (
    SpectralAsset,
    SpectralProduct,
    SpectralProductAssociation,
    SpectralProductContributor,
    SpectralSegment,
    SpectralSegmentContributor,
    SpectrumRun,
    SpectrumRunProduct,
)


def spectral_readiness_by_target(
    session_factory: sessionmaker[Session],
    target_ids: set[int],
) -> dict[int, list[dict[str, object]]]:
    """Return actionable included spectral products for selected targets."""
    if not target_ids:
        return {}
    with session_factory() as session:
        relevant: dict[int, set[int]] = defaultdict(set)
        for product_id, target_id in session.execute(
            select(
                SpectralProductAssociation.product_id,
                SpectralProductAssociation.target_id,
            ).where(SpectralProductAssociation.target_id.in_(target_ids))
        ):
            relevant[product_id].add(target_id)
        for product_id, target_id in session.execute(
            select(
                SpectralProductContributor.product_id,
                SpectralProductContributor.target_id,
            ).where(SpectralProductContributor.target_id.in_(target_ids))
        ):
            relevant[product_id].add(target_id)
        for product_id, target_id in session.execute(
            select(SpectrumRunProduct.product_id, SpectrumRun.target_id)
            .join(SpectrumRun, SpectrumRun.id == SpectrumRunProduct.run_id)
            .where(SpectrumRun.target_id.in_(target_ids))
        ):
            relevant[product_id].add(target_id)

        product_ids = set(relevant)
        products = {
            product.id: product for product in session.scalars(
                select(SpectralProduct).where(
                    SpectralProduct.id.in_(product_ids),
                    SpectralProduct.included.is_(True),
                )
            )
        }
        included_ids = set(products)
        association_ids = set(session.scalars(
            select(SpectralProductAssociation.product_id).where(
                SpectralProductAssociation.product_id.in_(included_ids)
            )
        ))
        contributor_ids = set(session.scalars(
            select(SpectralProductContributor.product_id).where(
                SpectralProductContributor.product_id.in_(included_ids)
            )
        ))
        asset_ids = set(session.scalars(
            select(SpectralAsset.product_id).where(
                SpectralAsset.product_id.in_(included_ids)
            )
        ))
        overridden_segments = list(session.scalars(
            select(SpectralSegment).where(
                SpectralSegment.product_id.in_(included_ids),
                SpectralSegment.contributors_overridden.is_(True),
            )
        ))
        overridden_segment_ids = {segment.id for segment in overridden_segments}
        segment_contributor_ids = set(session.scalars(
            select(SpectralSegmentContributor.segment_id).where(
                SpectralSegmentContributor.segment_id.in_(overridden_segment_ids)
            )
        ))

        result: dict[int, list[dict[str, object]]] = defaultdict(list)
        for product_id, product in products.items():
            issues = _product_issues(
                product_id,
                association_ids=association_ids,
                contributor_ids=contributor_ids,
                asset_ids=asset_ids,
                overridden_segments=overridden_segments,
                segment_contributor_ids=segment_contributor_ids,
            )
            if not issues:
                continue
            row = {
                "product_id": product.id,
                "provider": product.provider,
                "source_id": product.source_id,
                "instrument": product.instrument,
                "issues": issues,
                "priority": "high",
                "recommended_action": _recommended_action(issues),
            }
            for target_id in relevant[product_id]:
                result[target_id].append(row)
        return {
            target_id: sorted(rows, key=lambda row: int(row["product_id"]))
            for target_id, rows in result.items()
        }


def _product_issues(
    product_id: int,
    *,
    association_ids: set[int],
    contributor_ids: set[int],
    asset_ids: set[int],
    overridden_segments: list[SpectralSegment],
    segment_contributor_ids: set[int],
) -> list[str]:
    issues = []
    if product_id not in association_ids:
        issues.append("missing_observation_target")
    if product_id not in contributor_ids:
        issues.append("missing_contributors")
    if product_id not in asset_ids:
        issues.append("missing_asset")
    for segment in overridden_segments:
        if (
            segment.product_id == product_id
            and segment.id not in segment_contributor_ids
        ):
            issues.append(f"empty_segment_contributors:{segment.segment_key}")
    return issues


def _recommended_action(issues: list[str]) -> str:
    labels = []
    if "missing_observation_target" in issues:
        labels.append("assign the observation target")
    if "missing_contributors" in issues:
        labels.append("assign physical contributors")
    if "missing_asset" in issues:
        labels.append("attach the spectral asset")
    if any(value.startswith("empty_segment_contributors:") for value in issues):
        labels.append("assign segment contributors")
    return "complete spectrum: " + "; ".join(labels)
