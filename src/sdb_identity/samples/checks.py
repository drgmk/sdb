from __future__ import annotations

from dataclasses import asdict, dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..models.identity import ExternalIdentifier, Target
from ..service import TargetRegistrar
from ..targets import resolve_targets


@dataclass(frozen=True)
class SampleTargetMatch:
    sdbid: str
    main_id: str


@dataclass(frozen=True)
class SampleTargetCheckItem:
    requested_name: str
    status: str
    matches: tuple[SampleTargetMatch, ...] = ()


@dataclass(frozen=True)
class SampleTargetCheckResult:
    requested_count: int
    existing_count: int
    new_count: int
    ambiguous_count: int
    items: tuple[SampleTargetCheckItem, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            **asdict(self),
            "items": [
                {
                    **asdict(item),
                    "matches": [asdict(match) for match in item.matches],
                }
                for item in self.items
            ],
        }


class SampleTargetCheckService:
    """Classify sample identifiers from local SDB state without network I/O."""

    def __init__(self, session_factory: sessionmaker[Session]):
        self.sessions = session_factory

    def check(self, references) -> SampleTargetCheckResult:
        requested = tuple(dict.fromkeys(
            " ".join(str(value or "").split())
            for value in references
            if str(value or "").strip()
        ))
        if not requested:
            raise ValueError("at least one target identifier is required")
        if len(requested) > 1000:
            raise ValueError("sample checks are limited to 1000 targets")

        items = []
        with self.sessions() as session:
            main_ids: dict[int, str] = {}
            for reference in requested:
                targets = resolve_targets(session, reference)
                for target in targets:
                    if target.id not in main_ids:
                        main_ids[target.id] = _main_id(session, target)
                matches = tuple(SampleTargetMatch(
                    target.sdbid, main_ids[target.id],
                ) for target in targets)
                status = (
                    "new" if not matches
                    else "existing" if len(matches) == 1
                    else "ambiguous"
                )
                items.append(SampleTargetCheckItem(
                    requested_name=reference,
                    status=status,
                    matches=matches,
                ))
        return SampleTargetCheckResult(
            requested_count=len(items),
            existing_count=sum(item.status == "existing" for item in items),
            new_count=sum(item.status == "new" for item in items),
            ambiguous_count=sum(item.status == "ambiguous" for item in items),
            items=tuple(items),
        )


def _main_id(session: Session, target: Target) -> str:
    value = TargetRegistrar.target_primary_identity(session, target)
    if value:
        return " ".join(value.split())
    value = session.scalar(
        select(ExternalIdentifier.value)
        .where(
            ExternalIdentifier.target_id == target.id,
            ExternalIdentifier.source == "simbad",
        )
        .order_by(ExternalIdentifier.id)
        .limit(1)
    )
    return " ".join((value or target.sdbid).split())
