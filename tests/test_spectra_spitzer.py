from __future__ import annotations

import pytest
from sqlalchemy import func, select

from sdb_identity.models.spectra import SpectralObservationIndex
from sdb_identity.service import AddRequest, IdentityService
from sdb_identity.spectra.spitzer import (
    index_spitzer_observation_log,
    read_spitzer_observation_log,
    search_spitzer_observations,
)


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
