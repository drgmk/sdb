from __future__ import annotations

from dataclasses import asdict, dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..models.samples import Sample
from ..progress import NULL_PROGRESS
from ..target_import import TargetImportResult, TargetImportService
from .service import SampleService


@dataclass(frozen=True)
class SampleAcquisitionResult:
    sample: str
    owner_username: str | None
    created_sample: bool
    requested_count: int
    succeeded_count: int
    failed_count: int
    added_members: int
    skipped_members: int
    import_result: TargetImportResult

    def as_dict(self) -> dict[str, object]:
        value = asdict(self)
        value["import_result"] = self.import_result.as_dict()
        return value


class SampleAcquisitionService:
    """Import targets and attach successes to one owned sample."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        target_import: TargetImportService,
    ):
        self.sessions = session_factory
        self.target_import = target_import
        self.samples = SampleService(session_factory)

    def acquire(
        self,
        name: str,
        target_names,
        *,
        owner_username: str | None,
        visibility: str = "private",
        note: str | None = None,
        providers,
        actor: str | None,
        reason: str | None = None,
        command: str = "sample acquire",
    ) -> SampleAcquisitionResult:
        clean_name = SampleService._name(name)
        with self.sessions() as session:
            existing = session.scalar(
                select(Sample).where(Sample.name == clean_name)
            )
        created_sample = existing is None
        if existing is None and not str(owner_username or "").strip():
            raise ValueError("an owner is required when creating a sample")
        if existing is not None and existing.owner_username != owner_username:
            raise PermissionError(
                f"sample {clean_name} belongs to another user"
            )

        identify_many = getattr(self.target_import, "identify_many", None)
        follow_up_many = getattr(self.target_import, "follow_up_many", None)
        staged = identify_many is not None and follow_up_many is not None
        identified = (
            identify_many(target_names, command=command)
            if staged
            else self.target_import.import_many(
                target_names,
                providers=providers,
                command=command,
            )
        )
        successful = [
            item.sdbid for item in identified.items
            if item.status != "failed" and item.sdbid is not None
        ]
        membership = {"added": 0, "skipped": 0}
        if successful:
            getattr(self.target_import, "reporter", NULL_PROGRESS).step(
                f"Adding {len(successful)} resolved targets to the sample"
            )
            if existing is None:
                self.samples.create(
                    clean_name,
                    note=note,
                    owner_username=owner_username,
                    visibility=visibility,
                )
            membership = self.samples.add_many(
                clean_name,
                successful,
                actor=actor,
                reason=reason,
                suggested_reason=(
                    f"Imported {len(successful)} resolved targets into "
                    f"sample {clean_name}"
                ),
            )
        imported = (
            follow_up_many(identified, providers=providers)
            if staged
            else identified
        )
        return SampleAcquisitionResult(
            sample=clean_name,
            owner_username=owner_username,
            created_sample=created_sample and bool(successful),
            requested_count=imported.requested_count,
            succeeded_count=imported.succeeded_count,
            failed_count=imported.failed_count,
            added_members=membership["added"],
            skipped_members=membership["skipped"],
            import_result=imported,
        )
