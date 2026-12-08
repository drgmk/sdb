from __future__ import annotations

import json

import numpy as np
from astropy.io import fits
from sqlalchemy import func, select

from sdb_identity.cli import main
from sdb_identity.models.spectra import SpectralProduct
from sdb_identity.service import AddRequest, IdentityService
from sdb_identity.spectra import SpectralService
from sdb_identity.spectra.legacy import (
    import_legacy_spectra,
    read_legacy_spectrum_dump,
)
from sdb_identity.target_lifecycle import set_target_lifecycle


LEGACY_IDS = {
    "AB": "sdb-v2-010000.00-200000.0",
    "A": "sdb-v2-010000.20-200000.0",
    "B": "sdb-v2-010000.40-200000.0",
}


def _legacy_dump(tmp_path, *, aor_key=5362176):
    path = tmp_path / "legacy.sql"
    path.write_text(
        """
INSERT INTO `simbad` (`sdbid`, `main_id`, `sp_type`)
VALUES
\t('sdb-v2-010000.00-200000.0','HD 123 AB','F5V'),
\t('sdb-v2-010000.20-200000.0','HD 123 A','F5V'),
\t('sdb-v2-010000.40-200000.0','HD 123 B','G2V');
INSERT INTO `spectra` (`sdbid`, `instrument`, `aor_key`, `bibcode`, `private`)
VALUES
\t('sdb-v2-010000.00-200000.0','irsstare',{aor},'2011ApJS..196....8L',0),
\t('sdb-v2-010000.20-200000.0','irsstare',{aor},'2011ApJS..196....8L',0),
\t('sdb-v2-010000.40-200000.0','irsstare',{aor},'2011ApJS..196....8L',1);
INSERT INTO `spectra_exclude` (`aor_key`, `instrument`, `exclude`, `note`)
VALUES
\t({aor},'irsstare',1,'Slit includes a contaminant.');
""".format(aor=aor_key),
        encoding="latin-1",
    )
    return path


def _cassis_asset(tmp_path, *, aor_key=5362176):
    directory = tmp_path / "legacy-assets" / "cassis" / "irsstare"
    directory.mkdir(parents=True)
    path = directory / f"cassis_yaaar_spcfw_{aor_key}t.fits"
    rows = []
    for module, wavelengths in (
        (0, np.linspace(7.5, 14.0, 8)),
        (3, np.linspace(14.0, 21.0, 7)),
    ):
        for wavelength in wavelengths:
            row = np.zeros(15, dtype=np.float32)
            row[0] = wavelength
            row[1] = wavelength / 10
            row[2] = 0.1
            row[8] = module
            rows.append(row)
    hdu = fits.PrimaryHDU(np.asarray(rows))
    names = (
        "wavelength", "flux", "error (RMS+SYS)", "error (RMS)",
        "error (SYS)", "offset uncertainty (CAL)", "sky", "sky error",
        "module", "order", "nod", "status", "flag1", "flag2", "flag3",
    )
    for index, name in enumerate(names, start=1):
        hdu.header[f"COL{index:02d}DEF"] = name
    hdu.header["BUNIT"] = "Jy"
    hdu.header["CASVE"] = "7"
    hdu.header["AORKEY"] = str(aor_key)
    hdu.header["OBJECT"] = "HD_123"
    hdu.header["RA_AVG"] = 15.0
    hdu.header["DEC_AVG"] = -20.0
    hdu.writeto(path)
    return directory.parents[1], path


def _current_targets(session_factory):
    service = IdentityService(session_factory)
    targets = {
        "AB": service.add(AddRequest(ra_deg=15.0, dec_deg=-20.0)),
        "A": service.add(AddRequest(ra_deg=15.0008333333, dec_deg=-20.0)),
        "B": service.add(AddRequest(ra_deg=15.0016666667, dec_deg=-20.0)),
    }
    for label, target in targets.items():
        set_target_lifecycle(
            session_factory,
            target.sdbid,
            role="composite" if label == "AB" else "physical",
            state="system_only" if label == "AB" else "active",
            actor="test",
            reason="legacy migration fixture",
        )
    return targets


def test_legacy_dump_reader_only_extracts_migration_tables(tmp_path):
    dump = read_legacy_spectrum_dump(_legacy_dump(tmp_path))

    assert len(dump.rows) == 3
    assert dump.rows[0].legacy_sdbid == LEGACY_IDS["AB"]
    assert dump.rows[-1].private is True
    assert dump.simbad_main_ids[LEGACY_IDS["A"]] == "HD 123 A"
    exclusion = dump.exclusions[("irsstare", 5362176)]
    assert exclusion.excluded is True
    assert exclusion.note == "Slit includes a contaminant."


def test_legacy_migration_groups_shared_aor_and_is_idempotent(
    session_factory, tmp_path,
):
    targets = _current_targets(session_factory)
    sql_dump = _legacy_dump(tmp_path)
    legacy_root, _ = _cassis_asset(tmp_path)
    asset_root = tmp_path / "assets"
    arguments = dict(
        sql_dump=sql_dump,
        legacy_asset_root=legacy_root,
        actor="test",
    )

    preview = import_legacy_spectra(
        session_factory, asset_root, **arguments,
    )
    assert preview["status_counts"] == {"ready": 1}
    assert preview["imported_count"] == 0
    with session_factory() as session:
        assert session.scalar(select(func.count(SpectralProduct.id))) == 0

    result = import_legacy_spectra(
        session_factory, asset_root, apply=True, **arguments,
    )
    assert result["status_counts"] == {"imported": 1}
    assert result["imported_count"] == 1
    assert result["excluded_count"] == 1
    item = result["items"][0]
    assert item["observation_target"] == targets["AB"].sdbid
    assert item["contributors"] == [
        targets["A"].sdbid,
        targets["B"].sdbid,
    ]

    status = SpectralService(session_factory, asset_root).status(
        targets["AB"].sdbid,
    )
    assert len(status) == 1
    assert status[0]["included"] is False
    assert status[0]["contributors"] == item["contributors"]
    assert {row["key"] for row in status[0]["segments"]} == {"SL1", "LL2"}

    repeated = import_legacy_spectra(
        session_factory, asset_root, apply=True, **arguments,
    )
    assert repeated["status_counts"] == {"already_imported": 1}
    assert repeated["imported_count"] == 0
    with session_factory() as session:
        assert session.scalar(select(func.count(SpectralProduct.id))) == 1


def test_legacy_migration_reports_missing_assets_without_writing(
    session_factory, tmp_path,
):
    _current_targets(session_factory)

    result = import_legacy_spectra(
        session_factory,
        tmp_path / "assets",
        sql_dump=_legacy_dump(tmp_path),
        legacy_asset_root=tmp_path / "empty-legacy-assets",
        actor="test",
        apply=True,
    )

    assert result["status_counts"] == {"asset_missing": 1}
    assert result["imported_count"] == 0
    with session_factory() as session:
        assert session.scalar(select(func.count(SpectralProduct.id))) == 0


def test_legacy_spectra_cli_checks_actor_only_with_apply(
    db_path, session_factory, tmp_path, monkeypatch, capsys,
):
    _current_targets(session_factory)
    monkeypatch.delenv("SDB_ACTOR", raising=False)
    config = tmp_path / "empty.toml"
    config.write_text("")
    command = [
        "--database", str(db_path), "--config", str(config),
        "spectra", "import-legacy", str(_legacy_dump(tmp_path)),
        str(tmp_path / "empty-legacy-assets"),
    ]
    assert main(command) == 0
    assert json.loads(capsys.readouterr().out)["status_counts"] == {"asset_missing": 1}

    assert main(command + ["--apply", "--actor", "not-registered"]) == 2
    assert "is not registered in this database" in capsys.readouterr().err
