"""Revision-aware cache for expensive target sky documents."""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
from threading import RLock
from typing import Iterable

from sqlalchemy.orm import Session, sessionmaker

from ..spectra import SpectralService
from .sky_render import render_review_sky_html
from .sky_view import build_review_sky_view


class ReviewSkyCache:
    """Cache rendered projections and invalidate only related systems."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        asset_root: Path | None,
        max_entries: int = 64,
    ) -> None:
        self.session_factory = session_factory
        self.asset_root = asset_root
        self.max_entries = max(1, int(max_entries))
        self._entries: OrderedDict[
            tuple[str, float | None, str], tuple[frozenset[str], str]
        ] = OrderedDict()
        self._fingerprint = self._database_fingerprint()
        self._lock = RLock()

    def render(
        self,
        sdbid: str,
        *,
        radius_arcsec: float | None,
        base_path: str,
    ) -> str:
        key = (str(sdbid), radius_arcsec, str(base_path))
        with self._lock:
            self._detect_external_change()
            cached = self._entries.get(key)
            if cached is not None:
                self._entries.move_to_end(key)
                return cached[1]

        bind = self.session_factory.kw.get("bind")
        monitor = None if bind is None else bind.connect()
        try:
            data_version = (
                None if monitor is None
                else monitor.exec_driver_sql("PRAGMA data_version").scalar_one()
            )
            view = build_review_sky_view(
                self.session_factory,
                sdbid,
                radius_arcsec=radius_arcsec,
            )
            spectral_preview = (
                {"traces": [], "errors": []}
                if self.asset_root is None
                else SpectralService(
                    self.session_factory, self.asset_root,
                ).preview_traces(sdbid)
            )
            document = render_review_sky_html(
                view,
                embedded=True,
                spectral_preview=spectral_preview,
                base_path=base_path,
                shared_plotly=True,
            )
            unchanged = (
                monitor is None
                or monitor.exec_driver_sql(
                    "PRAGMA data_version"
                ).scalar_one() == data_version
            )
        finally:
            if monitor is not None:
                monitor.close()
        related = _related_targets(view)
        with self._lock:
            # PRAGMA data_version distinguishes a concurrent commit from the
            # harmless SQLite sidecar changes caused by our own reads.
            if unchanged:
                self._fingerprint = self._database_fingerprint()
                self._entries[key] = (related, document)
                self._entries.move_to_end(key)
                while len(self._entries) > self.max_entries:
                    self._entries.popitem(last=False)
        return document

    def invalidate_related(
        self, target_references: Iterable[str] = (),
    ) -> None:
        references = {str(value) for value in target_references if value}
        with self._lock:
            if not references:
                self._entries.clear()
            else:
                for key, (related, _) in tuple(self._entries.items()):
                    if references & related:
                        self._entries.pop(key, None)
            # Acknowledge this in-process write so unrelated targets remain
            # warm. A later external SQLite change still clears everything.
            self._fingerprint = self._database_fingerprint()

    def invalidate(self) -> None:
        self.invalidate_related()

    def _detect_external_change(self) -> None:
        fingerprint = self._database_fingerprint()
        if fingerprint != self._fingerprint:
            self._entries.clear()
            self._fingerprint = fingerprint

    def _database_fingerprint(self) -> tuple[tuple[int, int] | None, ...] | None:
        bind = self.session_factory.kw.get("bind")
        database = None if bind is None else bind.url.database
        if not database or database == ":memory:":
            return None
        path = Path(database)
        # The shared-memory sidecar tracks WAL reader coordination and can
        # change during an ordinary read. The database and WAL files are the
        # durable states whose metadata changes when content changes.
        return tuple(self._file_state(value) for value in (
            path,
            Path(f"{path}-wal"),
        ))

    @staticmethod
    def _file_state(path: Path) -> tuple[int, int] | None:
        try:
            stat = path.stat()
        except FileNotFoundError:
            return None
        return stat.st_mtime_ns, stat.st_size


def _related_targets(view: object) -> frozenset[str]:
    references = {str(view.sdbid)}
    context = view.system_context or {}
    references.update(
        str(row["sdbid"])
        for row in context.get("nearby_sdb_targets", ())
        if row.get("sdbid")
    )
    for point in view.points:
        references.update(
            str(value) for value in point.linked_target_sdbids if value
        )
        if point.run_target_sdbid:
            references.add(str(point.run_target_sdbid))
    return frozenset(references)
