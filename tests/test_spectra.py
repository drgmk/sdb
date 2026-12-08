from __future__ import annotations

import hashlib
import json

import pytest
import yaml
import numpy as np
from astropy.io import fits
from astropy.table import Table
from sqlalchemy import select

from sdb_identity.access import UserService
from sdb_identity.cli import main
from sdb_identity.models.spectra import (
    SpectralProduct,
    SpectralProductAssociationAction,
    SpectralProductContributorAction,
    SpectralSegment,
)
from sdb_identity.package_export import PackageExportService
from sdb_identity.progress import ProgressReporter
from sdb_identity.samples.service import SampleService
from sdb_identity.service import AddRequest, IdentityService
from sdb_identity.spectra import SpectralService, inspect_spectral_asset
from sdb_identity.spectra.service import inspect_spectral_file


def _target(session_factory):
    target = IdentityService(session_factory).add(
        AddRequest(ra_deg=10, dec_deg=-20)
    )
    samples = SampleService(session_factory)
    samples.create("spectral")
    samples.add("spectral", target.sdbid, actor="test", reason="fixture")
    return target


def _csv(tmp_path, name="spectrum.csv", scale=1.0):
    path = tmp_path / name
    path.write_text(
        "5,1,0.1\n10,{0},0.2\n20,0.5,0.1\n".format(2 * scale),
        encoding="utf-8",
    )
    return path


def test_cassis_inspection_indexes_actual_low_resolution_modules(tmp_path):
    path = tmp_path / "cassis.fits"
    rows = []
    for module, wavelengths in (
        (0, np.linspace(7.5, 14.0, 8)),
        (2, np.linspace(20.0, 37.0, 9)),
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
    hdu.header["AORKEY"] = "5362176"
    hdu.header["OBJECT"] = "HD_8907_1"
    hdu.header["RA_AVG"] = 22.1432
    hdu.header["DEC_AVG"] = 42.2676
    hdu.header["MJD_OBS"] = 53372.919
    hdu.writeto(path)

    inspection = inspect_spectral_asset(path, "cassis-irs")
    segments = inspection.segments

    assert [value.key for value in segments] == ["SL1", "LL2", "LL1"]
    assert [value.point_count for value in segments] == [8, 7, 9]
    assert all(value.resolving_power == 100 for value in segments)
    assert inspection.provider == "cassis_irs"
    assert inspection.release == "CASSIS 7"
    assert inspection.product_key == "5362176:cassis"
    assert inspection.source_id == "5362176"
    assert inspection.instrument == "Spitzer IRS"
    assert inspection.mode == "low-resolution"
    assert inspection.observation_id == "5362176"
    assert inspection.target_name == "HD_8907_1"
    assert inspection.ra_deg == pytest.approx(22.1432)
    assert inspection.dec_deg == pytest.approx(42.2676)
    assert inspection.observed_at.isoformat().startswith("2005-01-02")


def test_local_spectrum_import_is_canonical_and_audited(
    session_factory, tmp_path,
):
    target = _target(session_factory)
    assets = tmp_path / "assets"
    service = SpectralService(session_factory, assets)
    result = service.import_file(
        _csv(tmp_path),
        provider="local",
        release="draft-1",
        product_key="gx-and:irs",
        source_id="GX And spectrum",
        format="csv",
        observation_target=target.sdbid,
        contributors=[target.sdbid],
        actor="test",
        instrument="test spectrograph",
    )

    stored = assets / result.asset_key
    assert stored.is_file()
    assert hashlib.sha256(stored.read_bytes()).hexdigest() == result.sha256
    assert result.segment_keys == ("spectrum",)
    with session_factory() as session:
        product = session.get(SpectralProduct, result.product_id)
        segment = session.scalar(select(SpectralSegment))
        associations = list(session.scalars(select(
            SpectralProductAssociationAction
        )))
        contributors = list(session.scalars(select(
            SpectralProductContributorAction
        )))
    assert product.instrument == "test spectrograph"
    assert (
        segment.wavelength_min_um,
        segment.wavelength_max_um,
        segment.point_count,
    ) == (5.0, 20.0, 3)
    assert [row.action for row in associations] == ["assign"]
    assert [row.action for row in contributors] == ["assign"]
    assert associations[0].reason.startswith("Imported local spectrum")
    status = service.status(target.sdbid)
    assert status[0]["observation_target"] == target.sdbid
    assert status[0]["contributors"] == [target.sdbid]
    assert status[0]["segments"][0]["contributors_inherited"] is True
    assert status[0]["segments"][0]["eligibility_inherited"] is True


def test_spectral_preview_returns_compact_browser_trace(
    session_factory, tmp_path,
):
    target = _target(session_factory)
    spectrum = tmp_path / "preview.csv"
    spectrum.write_text(
        "\n".join(f"{value},{value / 10},0.1" for value in range(1, 501))
        + "\n",
        encoding="utf-8",
    )
    service = SpectralService(session_factory, tmp_path / "assets")
    service.import_file(
        spectrum,
        provider="local",
        release="test",
        product_key="preview",
        source_id="preview spectrum",
        format="csv",
        observation_target=target.sdbid,
        contributors=[target.sdbid],
        actor="test",
        instrument="test spectrograph",
    )

    preview = service.preview_traces(
        target.sdbid, max_points_per_segment=40,
    )

    assert preview["errors"] == []
    trace = preview["traces"][0]
    assert trace["segment"] == "spectrum"
    assert trace["contributors"] == [target.sdbid]
    assert trace["included"] is True
    assert trace["original_point_count"] == 500
    assert len(trace["wavelength_micron"]) == 40
    assert trace["wavelength_micron"][0] == 1
    assert trace["wavelength_micron"][-1] == 500


def test_spectrum_export_writes_portable_sdf_manifest(
    session_factory, tmp_path, capsys,
):
    target = _target(session_factory)
    assets = tmp_path / "assets"
    imported = SpectralService(session_factory, assets).import_file(
        _csv(tmp_path), provider="local", release="draft-1",
        product_key="one", source_id="friendly ID", format="csv",
        observation_target=target.sdbid, contributors=[target.sdbid],
        actor="test", instrument="test",
    )
    output = tmp_path / "export"
    service = PackageExportService(
        session_factory, asset_root=assets, reporter=ProgressReporter(enabled=True),
    )
    result = service.export(output, sample="spectral")

    package = output / target.sdbid
    payload = yaml.safe_load((package / "spectra.yml").read_text())
    assert payload["version"] == 1
    assert payload["spectra"][0]["id"] == "local:draft-1:one"
    assert payload["spectra"][0]["contributors"] == [target.sdbid]
    assert payload["spectra"][0]["sha256"] == imported.sha256
    asset = package / payload["spectra"][0]["file"]
    assert asset.is_file()
    assert hashlib.sha256(asset.read_bytes()).hexdigest() == imported.sha256
    rawphot = Table.read(
        package / f"{target.sdbid}-rawphot.txt", format="ascii.ipac",
    )
    assert rawphot.meta["keywords"]["sdf_package"]["value"] == "."
    assert rawphot.meta["keywords"]["spectra_manifest"]["value"] == (
        "spectra.yml"
    )

    manifest = json.loads(
        (output / f"export-{result.run_id}-manifest.json").read_text()
    )
    spectra = manifest["packages"][0]["spectra"]
    assert spectra["product_count"] == 1
    assert spectra["path"] == f"{target.sdbid}/spectra.yml"

    capsys.readouterr()
    rerun = service.export(output, sample="spectral")
    assert (rerun.exported, rerun.skipped, rerun.failed) == (0, 1, 0)
    assert "0 updated, 1 reused · Packages with spectra: 1" in capsys.readouterr().err

def test_product_and_segment_policy_are_reflected_in_export(
    session_factory, tmp_path,
):
    target = _target(session_factory)
    assets = tmp_path / "assets"
    service = SpectralService(session_factory, assets)
    imported = service.import_file(
        _csv(tmp_path), provider="local", release="1", product_key="one",
        source_id="one", format="csv", observation_target=target.sdbid,
        contributors=[target.sdbid], actor="test", instrument="test",
    )
    service.set_segment_override(
        imported.product_id, "spectrum", included=False,
        actor="test", reason="bad end of spectrum",
    )
    output = tmp_path / "export"
    PackageExportService(session_factory, asset_root=assets).export(
        output, sample="spectral",
    )
    manifest = yaml.safe_load(
        (output / target.sdbid / "spectra.yml").read_text()
    )
    assert manifest["spectra"][0]["segment_overrides"] == {
        "spectrum": {"include": False},
    }

    service.set_product_included(
        imported.product_id, False, actor="test", reason="not useful",
    )
    PackageExportService(session_factory, asset_root=assets).export(
        output, sample="spectral",
    )
    assert not (output / target.sdbid / "spectra.yml").exists()
    assert not (output / target.sdbid / "spectra").exists()
    rawphot = Table.read(
        output / target.sdbid / f"{target.sdbid}-rawphot.txt",
        format="ascii.ipac",
    )
    assert "spectra_manifest" not in rawphot.meta["keywords"]


def test_product_key_cannot_silently_change_assets(session_factory, tmp_path):
    target = _target(session_factory)
    service = SpectralService(session_factory, tmp_path / "assets")
    arguments = dict(
        provider="local", release="1", product_key="same", source_id="same",
        format="csv", observation_target=target.sdbid,
        contributors=[target.sdbid], actor="test", instrument="test",
    )
    service.import_file(_csv(tmp_path, "first.csv"), **arguments)
    with pytest.raises(ValueError, match="different file"):
        service.import_file(
            _csv(tmp_path, "second.csv", scale=2), **arguments,
        )


def test_spectral_package_without_asset_configuration_fails_cleanly(
    session_factory, tmp_path, capsys,
):
    target = _target(session_factory)
    SpectralService(session_factory, tmp_path / "assets").import_file(
        _csv(tmp_path), provider="local", release="1", product_key="one",
        source_id="one", format="csv", observation_target=target.sdbid,
        contributors=[target.sdbid], actor="test", instrument="test",
    )
    result = PackageExportService(
        session_factory, reporter=ProgressReporter(enabled=True),
    ).export(tmp_path / "export", sample="spectral")
    assert result.failed == 1
    manifest = json.loads(
        (tmp_path / "export" / f"export-{result.run_id}-manifest.json").read_text()
    )
    assert manifest["status"] == "partial"
    assert "no asset root" in manifest["items"][0]["error"]
    err = capsys.readouterr().err
    assert "fit packages: 0 ready, 1 failed" in err
    assert "0 updated, 0 reused · Packages with spectra: 0" in err


def test_spectra_cli_import_status_and_exclude(
    session_factory, db_path, tmp_path, capsys,
):
    UserService(session_factory).add("test")
    target = _target(session_factory)
    assets = tmp_path / "assets"
    config = tmp_path / "sdb.toml"
    config.write_text(f'[assets]\nroot = "{assets}"\n', encoding="utf-8")
    common = ["--config", str(config), "--database", str(db_path)]
    assert main(common + [
        "spectra", "import", str(_csv(tmp_path)), target.sdbid,
        "--contributors", target.sdbid,
        "--product-key", "cli-one",
        "--source-id", "CLI one",
        "--format", "csv",
        "--instrument", "test",
        "--actor", "test",
    ]) == 0
    imported = json.loads(capsys.readouterr().out)

    assert main(common + ["spectra", "status", target.sdbid]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["products"][0]["product_id"] == imported["product_id"]

    assert main(common + [
        "spectra", "exclude", str(imported["product_id"]),
        "--actor", "test",
    ]) == 0
    assert json.loads(capsys.readouterr().out)["included"] is False
