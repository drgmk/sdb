from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import select

from sdb_identity.catalogs.acquisition import CatalogAcquisitionService
from sdb_identity.metadata import MetadataQueryResult, MetadataService
from sdb_identity.models.identity import ExternalIdentifier
from sdb_identity.providers import ProviderError
from sdb_identity.reference.store import ReferenceStore
from sdb_identity.samples.service import SampleService
from sdb_identity.service import AddRequest, IdentityService
from sdb_identity.update import UpdateService
from tests.test_catalog import FakeBulkCatalog, FakeCatalog
from tests.test_metadata import (
    FakeBulkMetadataProvider,
    FakeMetadataProvider,
    snapshot,
)


def service(session_factory, tmp_path):
    return UpdateService(
        session_factory,
        ReferenceStore(tmp_path / "reference.sqlite"),
        metadata_factory=lambda: MetadataService(
            session_factory, FakeMetadataProvider(MetadataQueryResult("no_match"))
        ),
        catalog_factory=lambda: CatalogAcquisitionService(
            session_factory,
            {
                "2mass": FakeCatalog([]),
                "allwise": FakeCatalog(
                    [], name="allwise", release="fake-allwise", query_epoch=2010.3
                ),
            },
        ),
        workers=2,
    )


def test_update_target_refreshes_absent_results_then_skips_current(
    session_factory, tmp_path
):
    target = IdentityService(session_factory).add(AddRequest(ra_deg=10, dec_deg=-20))
    updater = service(session_factory, tmp_path)
    first = updater.update_target(target.sdbid, providers=("simbad", "2mass"))
    assert (first.refreshed, first.skipped, first.failed) == (2, 0, 0)
    assert {item.status for item in first.items} == {"no_match"}
    second = updater.update_target(target.sdbid, providers=("simbad", "2mass"))
    assert (second.refreshed, second.skipped) == (0, 2)


def test_update_reports_missing_snapshot_without_downloading_it(
    session_factory, tmp_path
):
    target = IdentityService(session_factory).add(AddRequest(ra_deg=10, dec_deg=-20))
    result = service(session_factory, tmp_path).update_target(
        target.sdbid, providers=("hip2",)
    )
    assert (result.missing, result.failed) == (1, 0)
    assert "reference fetch hip2" in result.items[0].detail


def test_update_all_runs_remote_jobs_for_each_target(session_factory, tmp_path):
    IdentityService(session_factory).add(AddRequest(ra_deg=10, dec_deg=-20))
    IdentityService(session_factory).add(AddRequest(ra_deg=20, dec_deg=-20))
    result = service(session_factory, tmp_path).update_all(providers=("2mass",))
    assert (result.target_count, result.refreshed, result.failed) == (2, 2, 0)


def test_update_explicit_sample_members_only(session_factory, tmp_path):
    first = IdentityService(session_factory).add(AddRequest(ra_deg=10, dec_deg=-20))
    IdentityService(session_factory).add(AddRequest(ra_deg=20, dec_deg=-20))
    samples = SampleService(session_factory)
    samples.create("selected")
    samples.add("selected", first.target_id, actor="grant", reason="test selection")

    members = samples.members("selected")
    result = service(session_factory, tmp_path).update_targets(
        [target.id for target in members], providers=("2mass",),
    )

    assert (result.target_count, result.refreshed, result.failed) == (1, 1, 0)
    assert {item.target_id for item in result.items} == {first.target_id}


def test_update_all_uses_bulk_capable_catalog_adapter(session_factory, tmp_path):
    IdentityService(session_factory).add(AddRequest(ra_deg=10, dec_deg=-20))
    IdentityService(session_factory).add(AddRequest(ra_deg=20, dec_deg=-20))
    adapter = FakeBulkCatalog([])
    updater = UpdateService(
        session_factory,
        ReferenceStore(tmp_path / "reference.sqlite"),
        metadata_factory=lambda: MetadataService(
            session_factory, FakeMetadataProvider(MetadataQueryResult("no_match"))
        ),
        catalog_factory=lambda: CatalogAcquisitionService(
            session_factory, {"2mass": adapter}
        ),
        workers=2,
    )

    result = updater.update_all(providers=("2mass",))

    assert (result.target_count, result.refreshed, result.failed) == (2, 2, 0)
    assert len(adapter.batches) == 1
    assert adapter.contexts == []


def test_update_targets_checkpoints_bulk_catalog_chunks(session_factory, tmp_path):
    targets = [
        IdentityService(session_factory).add(
            AddRequest(ra_deg=10 + offset, dec_deg=-20)
        )
        for offset in range(5)
    ]
    adapter = FakeBulkCatalog([])
    updater = UpdateService(
        session_factory,
        ReferenceStore(tmp_path / "reference.sqlite"),
        metadata_factory=lambda: MetadataService(
            session_factory, FakeMetadataProvider(MetadataQueryResult("no_match"))
        ),
        catalog_factory=lambda: CatalogAcquisitionService(
            session_factory, {"2mass": adapter}
        ),
        bulk_chunk_size=2,
    )

    result = updater.update_targets(
        [target.sdbid for target in targets], providers=("2mass",),
    )

    assert (result.refreshed, result.failed) == (5, 0)
    assert [len(batch) for batch in adapter.batches] == [2, 2, 1]


def test_update_defers_unavailable_bulk_providers_but_continues_others(
    session_factory, tmp_path,
):
    for offset in range(5):
        IdentityService(session_factory).add(AddRequest(ra_deg=10 + offset, dec_deg=-20))
    outage = ProviderError("remote endpoints unavailable", transient=True)
    adapter = FakeBulkCatalog([])
    adapter.bulk_error = outage
    metadata = FakeBulkMetadataProvider(MetadataQueryResult("no_match"))
    metadata_attempts = []
    query_many = metadata.query_many

    def unavailable(contexts):
        metadata_attempts.append(len(contexts))
        raise outage

    metadata.query_many = unavailable
    healthy = FakeBulkCatalog([], name="allwise")
    updater = UpdateService(
        session_factory, ReferenceStore(tmp_path / "reference.sqlite"),
        metadata_factory=lambda: MetadataService(session_factory, metadata),
        catalog_factory=lambda: CatalogAcquisitionService(
            session_factory, {"2mass": adapter, "allwise": healthy},
        ),
        bulk_chunk_size=2,
    )
    providers = ("simbad", "2mass", "allwise")
    summary = updater.update_all(providers=providers)
    assert summary.failed == 10
    assert summary.refreshed == 5
    assert {item.provider for item in summary.items if item.status == "deferred"} == {
        "simbad", "2mass",
    }
    assert metadata_attempts == [2, 2]
    assert [len(batch) for batch in adapter.batches] == [2, 2]
    assert not adapter.contexts

    metadata.query_many = query_many
    adapter.bulk_error = None
    recovered = updater.update_all(providers=providers)
    assert (recovered.refreshed, recovered.skipped, recovered.failed) == (10, 5, 0)


def test_update_targets_refreshes_snapshot_only_for_requested_targets(
    session_factory, tmp_path, monkeypatch,
):
    requested = IdentityService(session_factory).add(
        AddRequest(ra_deg=10, dec_deg=-20)
    )
    IdentityService(session_factory).add(AddRequest(ra_deg=20, dec_deg=-20))
    updater = service(session_factory, tmp_path)
    monkeypatch.setattr(
        updater.reference_store, "current_snapshot", lambda _provider: object()
    )
    adapter = SimpleNamespace(name="hip2", release="hip2@test")
    monkeypatch.setattr(
        "sdb_identity.catalogs.adapters.reference.snapshot_adapter",
        lambda provider, store: adapter,
    )
    refreshes = []

    class FakeAcquisitionService:
        def __init__(self, sessions, adapters):
            assert sessions is session_factory
            assert adapters == {"hip2": adapter}

        def refresh_many(self, target_ids, provider, *, chunk_size):
            refreshes.append((tuple(target_ids), provider, chunk_size))
            return (SimpleNamespace(
                target_id=requested.target_id,
                status="no_match",
                error=None,
            ),)

    monkeypatch.setattr(
        "sdb_identity.update.CatalogAcquisitionService",
        FakeAcquisitionService,
    )

    def fail_global_apply(*_args, **_kwargs):
        raise AssertionError("subset update used whole-database application")

    monkeypatch.setattr(
        "sdb_identity.update.ReferenceApplicationService.apply",
        fail_global_apply,
    )

    result = updater.update_targets(
        [requested.sdbid], providers=("hip2",),
    )

    assert refreshes == [((requested.target_id,), "hip2", 50)]
    assert (result.refreshed, result.failed) == (1, 0)
    assert result.items[0].target_id == requested.target_id


def test_update_all_uses_bulk_capable_simbad_metadata(session_factory, tmp_path):
    IdentityService(session_factory).add(AddRequest(ra_deg=10, dec_deg=-20))
    IdentityService(session_factory).add(AddRequest(ra_deg=20, dec_deg=-20))
    provider = FakeBulkMetadataProvider(MetadataQueryResult("no_match"))
    updater = UpdateService(
        session_factory,
        ReferenceStore(tmp_path / "reference.sqlite"),
        metadata_factory=lambda: MetadataService(session_factory, provider),
        catalog_factory=lambda: CatalogAcquisitionService(session_factory, {}),
        workers=2,
    )

    first = updater.update_all(providers=("simbad",))
    second = updater.update_all(providers=("simbad",))

    assert (first.target_count, first.refreshed, first.skipped, first.failed) == (2, 2, 0, 0)
    assert (second.refreshed, second.skipped, second.failed) == (0, 2, 0)
    assert [context.target_id for context in provider.contexts] == [1, 2]


def test_update_all_chunks_bulk_simbad_metadata(session_factory, tmp_path):
    for ra_deg in range(5):
        IdentityService(session_factory).add(
            AddRequest(ra_deg=10 + ra_deg, dec_deg=-20)
        )
    provider = FakeBulkMetadataProvider(MetadataQueryResult("no_match"))
    batches = []
    original_query_many = provider.query_many

    def query_many(contexts):
        batches.append([context.target_id for context in contexts])
        return original_query_many(contexts)

    provider.query_many = query_many
    updater = UpdateService(
        session_factory,
        ReferenceStore(tmp_path / "reference.sqlite"),
        metadata_factory=lambda: MetadataService(session_factory, provider),
        catalog_factory=lambda: CatalogAcquisitionService(session_factory, {}),
        workers=2,
        bulk_chunk_size=2,
    )

    result = updater.update_all(providers=("simbad",))

    assert (result.refreshed, result.failed) == (5, 0)
    assert batches == [[1, 2], [3, 4], [5]]


def test_update_all_stores_simbad_aliases_before_applying_snapshots(
    session_factory,
    tmp_path,
    monkeypatch,
):
    IdentityService(session_factory).add(AddRequest(ra_deg=10, dec_deg=-20))
    updater = UpdateService(
        session_factory,
        ReferenceStore(tmp_path / "reference.sqlite"),
        metadata_factory=lambda: MetadataService(
            session_factory,
            FakeMetadataProvider(MetadataQueryResult("match", (snapshot(),))),
        ),
        catalog_factory=lambda: CatalogAcquisitionService(session_factory, {}),
        workers=2,
    )
    monkeypatch.setattr(
        updater.reference_store, "current_snapshot", lambda _provider: object()
    )
    observed_aliases = []

    def apply_after_metadata(_service, provider, *, force=False):
        with session_factory() as session:
            observed_aliases.extend(session.scalars(
                select(ExternalIdentifier.value).where(
                    ExternalIdentifier.source == "simbad_metadata"
                )
            ))
        return SimpleNamespace(
            unchanged=False,
            targets=1,
            refreshed=1,
        )

    monkeypatch.setattr(
        "sdb_identity.update.ReferenceApplicationService.apply",
        apply_after_metadata,
    )

    result = updater.update_all(providers=("hip2", "simbad"))

    assert result.failed == 0
    assert "TYC 1-2-3" in observed_aliases
