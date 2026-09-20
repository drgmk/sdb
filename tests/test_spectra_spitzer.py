from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select

from sdb_identity.models.spectra import (
    SpectralObservationIndex,
    SpectralProduct,
    SpectrumRun,
    SpectrumRunObservation,
    SpectrumRunProduct,
)
from sdb_identity.cli import main
from sdb_identity.samples.service import SampleService
from sdb_identity.service import AddRequest, IdentityService
from sdb_identity.spectra import SpectralService, inspect_spectral_asset
from sdb_identity.spectra.readiness import spectral_readiness_by_target
from sdb_identity.spectra.spitzer import (
    discover_spitzer_observations,
    discover_spitzer_targets,
    index_spitzer_observation_log,
    read_spitzer_observation_log,
    search_spitzer_observations,
    spitzer_discovery_status,
)
from tests.test_spectra_legacy import _cassis_asset


HEADER = """Spitzer Space Telescope
TargetName                RA(J2000)    Dec(J2000)    PI                ProgName     pid   AOT         min_dur Start Of Execution (UTC)   AOR_key    AOR_LABEL
-----------------------------------------------------------------------------------------------------------------------------------------------------------------
"""


def _line(
    target="HD_8907",
    ra="01:28:34.36",
    dec="+42:16:03.70",
    date="2005-01-02",
    time="22:00:11.3",
    aor=5362176,
    label="IRSS-S248",
):
    return (
        f"{target:<26}{ra:<13}{dec:<14}{'Meyer':<18}{'RUBBLE':<15}"
        f"{148:<4}{'irsstare':<12}{28.56:>9.2f}{date:<11}{time:<13}"
        f"{aor:>10}  {label:<40}\n"
    )


def _moving_line():
    return (
        f"{'moving target':<26}{'2000198':<13}{'Eros':<14}"
        f"{'PI':<18}{'PROG':<15}{1:<4}{'irsstare':<12}{10.0:>9.2f}"
        f"{'2005-01-03':<11}{'00:00:00.0':<13}{123456:>10}  "
        f"{'moving target':<40}\n"
    )


def test_spitzer_log_parser_retains_positioned_irs_staring_rows(tmp_path):
    path = tmp_path / "spitzer_obslog.txt"
    path.write_text(
        HEADER
        + _line()
        + _moving_line()
        + _line(aor=5362176, label="replacement"),
        encoding="latin-1",
    )

    result = read_spitzer_observation_log(path)

    assert result.irsstare_lines == 3
    assert result.skipped_lines == 1
    assert result.duplicate_aors == 1
    assert len(result.observations) == 1
    observation = result.observations[0]
    assert observation.aor_key == 5362176
    assert observation.target_name == "HD_8907"
    assert observation.ra_deg == pytest.approx(22.143166666666665)
    assert observation.dec_deg == pytest.approx(42.26769444444444)
    assert observation.aor_label == "replacement"


def test_spitzer_index_is_idempotent_and_deactivates_absent_rows(
    session_factory, tmp_path,
):
    path = tmp_path / "spitzer_obslog.txt"
    path.write_text(HEADER + _line() + _line(aor=7777776), encoding="latin-1")

    first = index_spitzer_observation_log(session_factory, path)
    second = index_spitzer_observation_log(session_factory, path)

    assert first.inserted_count == 2
    assert second.inserted_count == 0
    assert second.updated_count == 2
    path.write_text(HEADER + _line(), encoding="latin-1")
    third = index_spitzer_observation_log(session_factory, path)
    assert third.deactivated_count == 1
    fourth = index_spitzer_observation_log(
        session_factory, path, release="corrected-final",
    )
    assert fourth.inserted_count == 1
    assert fourth.deactivated_count == 1
    with session_factory() as session:
        assert session.scalar(select(func.count(SpectralObservationIndex.id))) == 3
        assert session.scalar(select(func.count(SpectralObservationIndex.id)).where(
            SpectralObservationIndex.active.is_(True),
        )) == 1


def test_spitzer_lookup_propagates_target_to_observation_epoch(
    session_factory, tmp_path,
):
    # A target moving east at 1 arcsec/year reaches RA=01:00:00.333 near 2005.
    target = IdentityService(session_factory).add(AddRequest(
        ra_deg=15.0,
        dec_deg=0.0,
        epoch=2000.0,
        pm_ra_cosdec_masyr=1000.0,
        pm_dec_masyr=0.0,
    ))
    path = tmp_path / "spitzer_obslog.txt"
    path.write_text(
        HEADER + _line(
            target="moving star",
            ra="01:00:00.334",
            dec="+00:00:00.00",
            date="2005-01-01",
            time="00:00:00.0",
            aor=1234567,
        ),
        encoding="latin-1",
    )
    index_spitzer_observation_log(session_factory, path)

    matches = search_spitzer_observations(
        session_factory, target.sdbid, radius_arcsec=1.0,
    )

    assert len(matches) == 1
    assert matches[0].aor_key == 1234567
    assert matches[0].separation_arcsec < 0.02
    assert "aorKey=1234567" in matches[0].archive_url


def test_spitzer_discovery_retains_candidates_and_links_real_products(
    session_factory, tmp_path,
):
    target = IdentityService(session_factory).add(AddRequest(
        ra_deg=15.0, dec_deg=-20.0,
    ))
    log = tmp_path / "spitzer_obslog.txt"
    log.write_text(
        HEADER + _line(
            target="HD_123",
            ra="01:00:00.00",
            dec="-20:00:00.00",
            aor=5362176,
        ),
        encoding="latin-1",
    )
    index_spitzer_observation_log(session_factory, log)

    discovery = discover_spitzer_observations(
        session_factory, target.sdbid,
    )

    assert discovery.status == "matched"
    assert discovery.candidate_count == 1
    assert discovery.linked_product_count == 0
    current = spitzer_discovery_status(session_factory, target.sdbid)
    assert current is not None
    assert current["observations"][0]["product_ids"] == []
    assert spectral_readiness_by_target(
        session_factory, {target.target_id},
    ) == {}
    with session_factory() as session:
        assert session.scalar(select(func.count(SpectrumRun.id))) == 1
        assert session.scalar(
            select(func.count(SpectrumRunObservation.id))
        ) == 1
        assert session.scalar(select(func.count(SpectralProduct.id))) == 0

    _, cassis = _cassis_asset(tmp_path)
    inspection = inspect_spectral_asset(cassis, "cassis-irs")
    imported = SpectralService(
        session_factory, tmp_path / "assets",
    ).import_file(
        cassis,
        provider=inspection.provider,
        release=inspection.release,
        product_key=inspection.product_key,
        source_id=inspection.source_id,
        format="cassis-irs",
        observation_target=target.sdbid,
        contributors=[target.sdbid],
        actor="test",
        instrument=inspection.instrument,
        mode=inspection.mode,
        observation_id=inspection.observation_id,
        target_name=inspection.target_name,
        ra_deg=inspection.ra_deg,
        dec_deg=inspection.dec_deg,
        observed_at=inspection.observed_at,
        metadata=inspection.metadata,
        segments=inspection.segments,
    )

    linked = spitzer_discovery_status(session_factory, target.sdbid)
    assert linked is not None
    assert linked["product_count"] == 1
    assert linked["observations"][0]["product_ids"] == [imported.product_id]
    with session_factory() as session:
        assert session.scalar(select(func.count(SpectrumRunProduct.id))) == 1

    repeated = discover_spitzer_observations(
        session_factory, target.sdbid,
    )
    assert repeated.run_id != discovery.run_id
    assert repeated.linked_product_count == 1
    with session_factory() as session:
        runs = list(session.scalars(select(SpectrumRun).order_by(SpectrumRun.id)))
        assert [row.is_current for row in runs] == [False, True]
        assert session.scalar(select(func.count(SpectrumRunProduct.id))) == 2


def test_spitzer_discovery_requires_an_index(session_factory):
    target = IdentityService(session_factory).add(AddRequest(
        ra_deg=15.0, dec_deg=-20.0,
    ))

    with pytest.raises(ValueError, match="index is empty"):
        discover_spitzer_observations(session_factory, target.sdbid)


def test_spitzer_batch_discovery_reuses_index_and_retains_each_result(
    session_factory, tmp_path,
):
    service = IdentityService(session_factory)
    matched = service.add(AddRequest(ra_deg=15.0, dec_deg=-20.0))
    unmatched = service.add(AddRequest(ra_deg=25.0, dec_deg=-30.0))
    log = tmp_path / "spitzer_obslog.txt"
    log.write_text(
        HEADER + _line(
            target="matched",
            ra="01:00:00.00",
            dec="-20:00:00.00",
            aor=5362176,
        ),
        encoding="latin-1",
    )
    index_spitzer_observation_log(session_factory, log)

    results = discover_spitzer_targets(
        session_factory, [matched.sdbid, unmatched.sdbid, matched.sdbid],
    )

    assert [value.target for value in results] == [
        matched.sdbid, unmatched.sdbid,
    ]
    assert [value.discovery.status for value in results] == [
        "matched", "no_match",
    ]
    assert [value.discovery.candidate_count for value in results] == [1, 0]
    with session_factory() as session:
        assert session.scalar(select(func.count(SpectrumRun.id))) == 2
        assert session.scalar(select(func.count(SpectrumRunObservation.id))) == 1


def test_spitzer_discovery_cli_supports_sample_and_compact_all_output(
    session_factory, db_path, tmp_path, capsys,
):
    service = IdentityService(session_factory)
    matched = service.add(AddRequest(ra_deg=15.0, dec_deg=-20.0))
    unmatched = service.add(AddRequest(ra_deg=25.0, dec_deg=-30.0))
    samples = SampleService(session_factory)
    samples.create("irs")
    samples.add("irs", matched.sdbid, actor="test", reason="test sample")
    log = tmp_path / "spitzer_obslog.txt"
    log.write_text(
        HEADER + _line(
            target="matched",
            ra="01:00:00.00",
            dec="-20:00:00.00",
            aor=5362176,
        ),
        encoding="latin-1",
    )
    index_spitzer_observation_log(session_factory, log)

    assert main([
        "--database", str(db_path), "spectra", "discover-spitzer",
        "--sample", "irs",
    ]) == 0
    sample_result = json.loads(capsys.readouterr().out)
    assert sample_result["selection"] == {"kind": "sample", "value": "irs"}
    assert sample_result["selected_target_count"] == 1
    assert sample_result["targets"][0]["target"] == matched.sdbid

    assert main([
        "--database", str(db_path), "spectra", "discover-spitzer", "--all",
    ]) == 0
    all_result = json.loads(capsys.readouterr().out)
    assert all_result["selection"] == {"kind": "all", "value": None}
    assert all_result["selected_target_count"] == 2
    assert all_result["matched_target_count"] == 1
    assert all_result["no_match_target_count"] == 1
    assert "targets" not in all_result

    assert main([
        "--database", str(db_path), "spectra", "discover-spitzer", "--all",
        "--details",
    ]) == 0
    detailed = json.loads(capsys.readouterr().out)
    assert [value["target"] for value in detailed["targets"]] == sorted([
        matched.sdbid, unmatched.sdbid,
    ])
