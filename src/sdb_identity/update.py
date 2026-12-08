from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from typing import Callable, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .catalogs.acquisition import CatalogAcquisitionService
from .metadata import MetadataService
from .models.catalogs import CatalogRun
from .models.metadata import MetadataRun
from .models.identity import Target
from .progress import NULL_PROGRESS, ProgressReporter
from .reference.application import ReferenceApplicationService
from .catalogs.registry import (
    REMOTE_CATALOG_PROVIDERS,
    SNAPSHOT_CATALOG_PROVIDERS,
)
from .reference.store import ReferenceStore
from .targets import resolve_target
from .vocabulary import PROVIDER_FAILURE_STATUSES, ProviderRunStatus


REMOTE_CATALOGS = REMOTE_CATALOG_PROVIDERS
SNAPSHOT_CATALOGS = SNAPSHOT_CATALOG_PROVIDERS
DEFAULT_PROVIDERS = ("simbad", *REMOTE_CATALOGS, *SNAPSHOT_CATALOGS)
_FAILED_CHUNKS_BEFORE_DEFER = 2


@dataclass(frozen=True)
class UpdateItem:
    target_id: int | None
    sdbid: str | None
    provider: str
    action: str
    status: str
    detail: str | None = None


@dataclass(frozen=True)
class UpdateSummary:
    target_count: int
    refreshed: int
    skipped: int
    missing: int
    failed: int
    items: tuple[UpdateItem, ...]


class UpdateService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        reference_store: ReferenceStore,
        *,
        metadata_factory: Callable[[], MetadataService],
        catalog_factory: Callable[[], CatalogAcquisitionService],
        workers: int = 4,
        bulk_chunk_size: int = 50,
        reporter: ProgressReporter | None = None,
    ):
        self.sessions = session_factory
        self.reference_store = reference_store
        self.metadata_factory = metadata_factory
        self.catalog_factory = catalog_factory
        self.workers = workers
        self.bulk_chunk_size = bulk_chunk_size
        self.reporter = reporter or NULL_PROGRESS

    def update_target(
        self,
        target_reference: str | int,
        *,
        force: bool = False,
        providers: Iterable[str] | None = None,
    ) -> UpdateSummary:
        selected = self._providers(providers)
        selected = tuple(
            provider
            for group in (
                ("simbad",) if "simbad" in selected else (),
                tuple(
                    provider for provider in selected
                    if provider in SNAPSHOT_CATALOGS
                ),
                tuple(
                    provider for provider in selected
                    if provider != "simbad" and provider not in SNAPSHOT_CATALOGS
                ),
            )
            for provider in group
        )
        with self.sessions() as session:
            target = resolve_target(session, target_reference)
            if target is None:
                raise KeyError(f"target not found: {target_reference}")
            target_id, sdbid = target.id, target.sdbid
        items = []
        for provider in self.reporter.iter(
            selected,
            desc=f"Updating {sdbid}",
            total=len(selected),
            unit="provider",
        ):
            with self.reporter.activity(f"{provider}: updating {sdbid}"):
                result = self._update_one(target_id, sdbid, provider, force=force)
            self.reporter.step(
                f"{provider}: {result.status}" + (f" · {result.detail}" if result.detail else "")
            )
            items.append(result)
        return self._summary(1, items)

    def update_all(
        self,
        *,
        force: bool = False,
        providers: Iterable[str] | None = None,
    ) -> UpdateSummary:
        selected = self._providers(providers)
        with self.sessions() as session:
            targets = [(target.id, target.sdbid) for target in session.scalars(
                select(Target).order_by(Target.id)
            )]
        self.reporter.step(f"Selected {len(targets):,} targets")
        with self.reporter.activity("Reading current provider results", announce=False):
            current = self._current_remote_provider_targets(targets, selected)
        items: list[UpdateItem] = []

        if "simbad" in selected:
            if self._metadata_supports_many():
                items.extend(self._update_metadata_many(
                    targets,
                    "simbad",
                    force=force,
                    current_target_ids=current.get("simbad", frozenset()),
                ))
            else:
                items.extend(self._run_ordinary_updates(
                    targets, ["simbad"], force=force, current=current,
                ))

        snapshot_providers = [
            provider for provider in selected if provider in SNAPSHOT_CATALOGS
        ]
        for provider in self.reporter.iter(
            snapshot_providers,
            desc="Applying reference snapshots",
            total=len(snapshot_providers),
            unit="provider",
        ):
            with self.reporter.activity(
                f"{provider}: applying local snapshot to {len(targets):,} targets"
            ):
                item = self._update_snapshot_all(provider, force=force)
            items.append(item)
            self.reporter.step(
                f"{provider}: {item.status}" + (f" · {item.detail}" if item.detail else "")
            )

        remote = [provider for provider in selected if provider in REMOTE_CATALOGS]
        bulk_providers = []
        ordinary_providers = []
        for provider in remote:
            if hasattr(
                self.catalog_factory().adapters.get(provider), "query_many"
            ):
                bulk_providers.append(provider)
            else:
                ordinary_providers.append(provider)
        for provider in self.reporter.iter(
            bulk_providers,
            desc="Bulk provider refresh",
            total=len(bulk_providers),
            unit="provider",
        ):
            items.extend(self._update_catalog_many(
                targets, provider, force=force,
                current_target_ids=current.get(provider, frozenset()),
            ))
        items.extend(self._run_ordinary_updates(
            targets, ordinary_providers, force=force, current=current,
        ))
        return self._summary(len(targets), items)

    def update_targets(
        self,
        target_references: Iterable[str | int],
        *,
        force: bool = False,
        providers: Iterable[str] | None = None,
    ) -> UpdateSummary:
        """Update a target subset, applying local snapshots in one bulk pass."""
        selected = self._providers(providers)
        targets = []
        with self.sessions() as session:
            for reference in target_references:
                target = resolve_target(session, reference)
                if target is None:
                    raise KeyError(f"target not found: {reference}")
                targets.append((target.id, target.sdbid))
        targets = list(dict.fromkeys(targets))
        self.reporter.step(f"Selected {len(targets):,} targets")
        with self.reporter.activity("Reading current provider results", announce=False):
            current = self._current_remote_provider_targets(targets, selected)
        items = []
        if "simbad" in selected:
            if self._metadata_supports_many():
                items.extend(self._update_metadata_many(
                    targets,
                    "simbad",
                    force=force,
                    current_target_ids=current.get("simbad", frozenset()),
                ))
            else:
                items.extend(self._run_ordinary_updates(
                    targets, ["simbad"], force=force, current=current,
                ))

        snapshot_providers = [
            provider for provider in selected if provider in SNAPSHOT_CATALOGS
        ]
        for provider in self.reporter.iter(
            snapshot_providers,
            desc="Applying reference snapshots",
            total=len(snapshot_providers),
            unit="provider",
        ):
            with self.reporter.activity(
                f"{provider}: applying local snapshot to {len(targets):,} targets"
            ):
                refreshed = self._update_snapshot_many(targets, provider, force=force)
            items.extend(refreshed)
            self._report_provider_summary(provider, refreshed)
            for item in refreshed:
                if item.action in {"missing", "failed"} and item.detail:
                    self.reporter.step(f"{provider}: {item.detail}")
                    break

        bulk_providers = []
        ordinary_providers = []
        for provider in (
            value for value in selected if value in REMOTE_CATALOGS
        ):
            if hasattr(
                self.catalog_factory().adapters.get(provider), "query_many"
            ):
                bulk_providers.append(provider)
            else:
                ordinary_providers.append(provider)
        for provider in self.reporter.iter(
            bulk_providers,
            desc="Bulk provider refresh",
            total=len(bulk_providers),
            unit="provider",
        ):
            items.extend(self._update_catalog_many(
                targets, provider, force=force,
                current_target_ids=current.get(provider, frozenset()),
            ))
        items.extend(self._run_ordinary_updates(
            targets, ordinary_providers, force=force, current=current,
        ))
        return self._summary(len(targets), items)

    def _update_snapshot_all(self, provider, *, force):
        snapshot = self.reference_store.current_snapshot(provider)
        if snapshot is None:
            return UpdateItem(
                None, None, provider, "missing", "missing",
                f"run 'sdb reference fetch {provider}'",
            )
        try:
            result = ReferenceApplicationService(
                self.sessions, self.reference_store
            ).apply(provider, force=force)
        except Exception as error:
            return UpdateItem(None, None, provider, "failed", "failed", str(error))
        return UpdateItem(
            None, None, provider,
            "skipped" if result.unchanged else "refreshed",
            "unchanged" if result.unchanged else "completed",
            f"{result.refreshed:,} of {result.targets:,} targets refreshed",
        )

    def _update_snapshot_many(self, targets, provider, *, force):
        """Apply one local snapshot only to the requested target subset.

        Whole-database reference application is intentionally reserved for
        :meth:`update_all`.  UI coverage repair and sample-scoped updates must
        not scan every catalogued target merely to fill gaps for a handful of
        systems.
        """
        snapshot = self.reference_store.current_snapshot(provider)
        if snapshot is None:
            return [UpdateItem(
                target_id, sdbid, provider, "missing", "missing",
                f"run 'sdb reference fetch {provider}'",
            ) for target_id, sdbid in targets]

        try:
            from .catalogs.adapters.reference import snapshot_adapter

            adapter = snapshot_adapter(provider, self.reference_store)
        except Exception as error:
            return [UpdateItem(
                target_id, sdbid, provider, "failed", "failed", str(error),
            ) for target_id, sdbid in targets]

        target_ids = [target_id for target_id, _sdbid in targets]
        current_target_ids = set()
        if not force and target_ids:
            with self.sessions() as session:
                current_target_ids.update(session.scalars(
                    select(CatalogRun.target_id).where(
                        CatalogRun.target_id.in_(target_ids),
                        CatalogRun.provider == provider,
                        CatalogRun.release == adapter.release,
                        CatalogRun.is_current.is_(True),
                    )
                ))

        items = [
            UpdateItem(target_id, sdbid, provider, "skipped", "current")
            for target_id, sdbid in targets
            if target_id in current_target_ids
        ]
        pending = [
            (target_id, sdbid) for target_id, sdbid in targets
            if target_id not in current_target_ids
        ]
        if not pending:
            return items

        service = CatalogAcquisitionService(
            self.sessions, {provider: adapter},
        )
        sdbid_by_target = dict(pending)
        try:
            refreshed = service.refresh_many(
                [target_id for target_id, _sdbid in pending],
                provider,
                chunk_size=self.bulk_chunk_size,
            )
        except Exception as error:
            items.extend(UpdateItem(
                target_id, sdbid, provider, "failed", "failed", str(error),
            ) for target_id, sdbid in pending)
            return items

        for result in refreshed:
            action = (
                "failed"
                if result.status in PROVIDER_FAILURE_STATUSES
                else "refreshed"
            )
            items.append(UpdateItem(
                result.target_id,
                sdbid_by_target.get(result.target_id),
                provider,
                action,
                result.status,
                result.error,
            ))
        return items

    def _update_catalog_many(
        self, targets, provider, *, force, current_target_ids=frozenset(),
    ):
        items = []
        pending = []
        for target_id, sdbid in targets:
            if not force and target_id in current_target_ids:
                items.append(UpdateItem(
                    target_id, sdbid, provider, "skipped", "current"
                ))
            else:
                pending.append((target_id, sdbid))
        if not pending:
            self._report_provider_summary(provider, items)
            return items
        service = self.catalog_factory()
        items.extend(self._refresh_remote_chunks(
            pending, provider,
            lambda target_ids: service.refresh_many(
                target_ids, provider, chunk_size=self.bulk_chunk_size,
            ),
        ))
        self._report_provider_summary(provider, items)
        return items

    def _update_metadata_many(
        self, targets, provider, *, force, current_target_ids=frozenset(),
    ):
        items = []
        pending = []
        for target_id, sdbid in targets:
            if not force and target_id in current_target_ids:
                items.append(UpdateItem(
                    target_id, sdbid, provider, "skipped", "current"
                ))
            else:
                pending.append((target_id, sdbid))
        if not pending:
            self._report_provider_summary(provider, items)
            return items
        items.extend(self._refresh_remote_chunks(
            pending, provider,
            lambda target_ids: self.metadata_factory().refresh_many(target_ids),
        ))
        self._report_provider_summary(provider, items)
        return items

    def _report_provider_summary(self, provider: str, items: list[UpdateItem]) -> None:
        counts = Counter(
            "deferred" if item.status == "deferred" else item.action for item in items
        )
        labels = (
            ("refreshed", "refreshed"), ("skipped", "already current"),
            ("missing", "missing"), ("failed", "failed"), ("deferred", "deferred"),
        )
        detail = " · ".join(
            f"{counts[key]:,} {label}" for key, label in labels if counts[key]
        )
        if detail:
            self.reporter.step(f"{provider}: {detail}")

    def _refresh_remote_chunks(self, pending, provider, refresh):
        items = []
        chunks = [
            pending[offset:offset + self.bulk_chunk_size]
            for offset in range(0, len(pending), self.bulk_chunk_size)
        ]
        sdbid_by_target = dict(pending)
        consecutive_failures = 0
        self.reporter.step(
            f"{provider}: {len(pending):,} targets to refresh in {len(chunks):,} batches"
        )
        for index, chunk in enumerate(self.reporter.iter(
            chunks, desc=f"Refreshing {provider} chunks", total=len(chunks), unit="chunk",
        )):
            label = f"{provider}: batch {index + 1:,}/{len(chunks):,} ({len(chunk):,} targets)"
            try:
                with self.reporter.activity(
                    label, announce=False, current=index, total=len(chunks), unit="chunk",
                ):
                    refreshed = refresh([target_id for target_id, _sdbid in chunk])
            except Exception as error:
                self.reporter.step(f"{label} failed: {error}")
                items.extend(UpdateItem(
                    target_id, sdbid, provider, "failed", "failed", str(error)
                ) for target_id, sdbid in chunk)
                continue
            for result in refreshed:
                action = (
                    "failed"
                    if result.status in PROVIDER_FAILURE_STATUSES
                    else "refreshed"
                )
                items.append(UpdateItem(
                    result.target_id,
                    sdbid_by_target.get(result.target_id),
                    provider,
                    action,
                    result.status,
                    result.error,
                ))
            failed = [result for result in refreshed if result.status in PROVIDER_FAILURE_STATUSES]
            if failed:
                error = next((result.error for result in failed if result.error), None)
                self.reporter.step(
                    f"{label}: {len(failed):,} failed" + (f" · {error}" if error else "")
                )
            if len(refreshed) == len(chunk) and all(
                result.status == ProviderRunStatus.TRANSIENT_FAILURE
                for result in refreshed
            ):
                consecutive_failures += 1
            else:
                consecutive_failures = 0
            if consecutive_failures >= _FAILED_CHUNKS_BEFORE_DEFER and index + 1 < len(chunks):
                remaining = pending[(index + 1) * self.bulk_chunk_size:]
                last_error = next(
                    (result.error for result in refreshed if result.error), None,
                )
                detail = (
                    f"{provider}: deferred {len(remaining)} targets after "
                    f"{consecutive_failures} consecutive batches failed; retry "
                    f"this provider after it recovers"
                )
                if last_error:
                    detail += f". Last error: {last_error}"
                self.reporter.step(detail)
                items.extend(UpdateItem(
                    target_id, sdbid, provider, "failed", "deferred", detail,
                ) for target_id, sdbid in remaining)
                break
        return items

    def _ordinary_update_jobs(
        self,
        targets: list[tuple[int, str]],
        providers: list[str],
        *,
        force: bool,
        current: dict[str, frozenset[int]] | None = None,
    ) -> tuple[list[UpdateItem], list[tuple[int, str, str]]]:
        skipped: list[UpdateItem] = []
        jobs: list[tuple[int, str, str]] = []
        for provider in providers:
            for target_id, sdbid in targets:
                is_current = (
                    target_id in (current or {}).get(provider, frozenset())
                    if provider == "simbad" or provider in REMOTE_CATALOGS
                    else self._ordinary_provider_is_current(target_id, provider)
                )
                if not force and is_current:
                    skipped.append(UpdateItem(
                        target_id, sdbid, provider, "skipped", "current"
                    ))
                else:
                    jobs.append((target_id, sdbid, provider))
        return skipped, jobs

    def _run_ordinary_updates(
        self,
        targets: list[tuple[int, str]],
        providers: list[str],
        *,
        force: bool,
        current: dict[str, frozenset[int]] | None = None,
    ) -> list[UpdateItem]:
        skipped, jobs = self._ordinary_update_jobs(
            targets, providers, force=force, current=current,
        )
        items = list(skipped)
        if not jobs:
            return items
        with self.reporter.activity(
            f"Refreshing {', '.join(providers)} ({len(jobs):,} provider runs)"
        ):
            scope = copy_context()
            with ThreadPoolExecutor(max_workers=self.workers) as executor:
                items.extend(self.reporter.iter(
                    executor.map(
                        lambda job: scope.copy().run(self._update_one, *job, force=force), jobs,
                    ),
                    desc="Refreshing providers", total=len(jobs), unit="run",
                ))
        return items

    def _current_remote_provider_targets(
        self,
        targets: list[tuple[int, str]],
        providers: Iterable[str],
    ) -> dict[str, frozenset[int]]:
        """Load current remote-provider state in bounded set queries."""
        selected = tuple(dict.fromkeys(providers))
        result: dict[str, set[int]] = {provider: set() for provider in selected}
        target_ids = [target_id for target_id, _sdbid in targets]
        metadata_providers = [provider for provider in selected if provider == "simbad"]
        catalog_providers = [provider for provider in selected if provider in REMOTE_CATALOGS]
        with self.sessions() as session:
            for offset in range(0, len(target_ids), 500):
                chunk = target_ids[offset:offset + 500]
                if metadata_providers:
                    for target_id, provider in session.execute(
                        select(MetadataRun.target_id, MetadataRun.provider).where(
                            MetadataRun.target_id.in_(chunk),
                            MetadataRun.provider.in_(metadata_providers),
                            MetadataRun.is_current.is_(True),
                        )
                    ):
                        result[provider].add(target_id)
                if catalog_providers:
                    for target_id, provider in session.execute(
                        select(CatalogRun.target_id, CatalogRun.provider).where(
                            CatalogRun.target_id.in_(chunk),
                            CatalogRun.provider.in_(catalog_providers),
                            CatalogRun.is_current.is_(True),
                        )
                    ):
                        result[provider].add(target_id)
        return {provider: frozenset(values) for provider, values in result.items()}

    def _ordinary_provider_is_current(self, target_id: int, provider: str) -> bool:
        if provider == "simbad":
            return self._has_metadata(target_id, provider)
        if provider in REMOTE_CATALOGS:
            return self._has_catalog(target_id, provider)
        return False

    def _metadata_supports_many(self) -> bool:
        service = self.metadata_factory()
        return service.provider is not None and hasattr(service.provider, "query_many")

    def _update_one(
        self, target_id: int, sdbid: str, provider: str, *, force: bool
    ) -> UpdateItem:
        try:
            if provider == "simbad":
                if not force and self._has_metadata(target_id, provider):
                    return UpdateItem(target_id, sdbid, provider, "skipped", "current")
                result = self.metadata_factory().refresh(target_id)
            elif provider in SNAPSHOT_CATALOGS:
                snapshot = self.reference_store.current_snapshot(provider)
                if snapshot is None:
                    return UpdateItem(
                        target_id, sdbid, provider, "missing", "missing",
                        f"run 'sdb reference fetch {provider}'",
                    )
                from .catalogs.adapters.reference import snapshot_adapter
                adapter = snapshot_adapter(provider, self.reference_store)
                if not force and self._has_catalog(
                    target_id, provider, release=adapter.release
                ):
                    return UpdateItem(target_id, sdbid, provider, "skipped", "current")
                result = CatalogAcquisitionService(
                    self.sessions, {provider: adapter}
                ).refresh(target_id, provider)
            else:
                if not force and self._has_catalog(target_id, provider):
                    return UpdateItem(target_id, sdbid, provider, "skipped", "current")
                result = self.catalog_factory().refresh(target_id, provider)
            action = "refreshed"
            if result.status in PROVIDER_FAILURE_STATUSES:
                action = "failed"
            return UpdateItem(
                target_id,
                sdbid,
                provider,
                action,
                result.status,
                getattr(result, "error", None),
            )
        except Exception as error:
            return UpdateItem(target_id, sdbid, provider, "failed", "failed", str(error))

    def _has_catalog(
        self, target_id: int, provider: str, *, release: str | None = None
    ) -> bool:
        with self.sessions() as session:
            query = select(CatalogRun.id).where(
                CatalogRun.target_id == target_id,
                CatalogRun.provider == provider,
                CatalogRun.is_current.is_(True),
            )
            if release is not None:
                query = query.where(CatalogRun.release == release)
            return session.scalar(query.limit(1)) is not None

    def _has_metadata(self, target_id: int, provider: str) -> bool:
        with self.sessions() as session:
            return session.scalar(select(MetadataRun.id).where(
                MetadataRun.target_id == target_id,
                MetadataRun.provider == provider,
                MetadataRun.is_current.is_(True),
            ).limit(1)) is not None

    @staticmethod
    def _providers(providers: Iterable[str] | None) -> tuple[str, ...]:
        result = tuple(dict.fromkeys(providers or DEFAULT_PROVIDERS))
        unknown = set(result) - set(DEFAULT_PROVIDERS)
        if unknown:
            raise ValueError(f"unknown update providers: {', '.join(sorted(unknown))}")
        return result

    @staticmethod
    def _summary(target_count: int, items: list[UpdateItem]) -> UpdateSummary:
        return UpdateSummary(
            target_count=target_count,
            refreshed=sum(item.action == "refreshed" for item in items),
            skipped=sum(item.action == "skipped" for item in items),
            missing=sum(item.action == "missing" for item in items),
            failed=sum(item.action == "failed" for item in items),
            items=tuple(items),
        )
