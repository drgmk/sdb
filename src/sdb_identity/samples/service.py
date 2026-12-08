from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from ..decisions import DecisionContext
from ..models.access import User
from ..models.samples import (
    Sample,
    SampleDeletion,
    SampleGrant,
    SampleMembershipAction,
)
from ..models.identity import Target
from ..targets import resolve_target


@dataclass(frozen=True)
class SampleSummary:
    id: int
    name: str
    sample_date: date | None
    note: str | None
    owner_username: str | None
    visibility: str
    member_count: int


@dataclass(frozen=True)
class SampleDeletionSummary:
    deletion_id: int
    sample_id: int
    name: str
    member_count: int
    membership_action_count: int
    grant_count: int
    actor: str
    reason: str


@dataclass(frozen=True)
class EmptySampleDeletionSummary:
    name: str
    deleted: bool
    member_count: int
    deletion: SampleDeletionSummary | None = None


def sample_references(path: str | Path) -> tuple[str, ...]:
    """Read one-per-line text or the established CSV/TSV sample format."""

    path = Path(path)
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() not in {".csv", ".tsv"}:
        values = tuple(
            line.strip() for line in text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        )
        if not values:
            raise ValueError("sample file contains no target identifiers")
        return values
    delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
    rows = list(csv.DictReader(text.splitlines(), delimiter=delimiter))
    references = []
    for number, row in enumerate(rows, start=2):
        reference = next((
            str(row.get(key) or "").strip()
            for key in ("target", "sdbid", "name")
            if str(row.get(key) or "").strip()
        ), "")
        if not reference:
            raise ValueError(f"row {number} has no target, sdbid, or name")
        references.append(reference)
    if not references:
        raise ValueError("sample file contains no target identifiers")
    return tuple(references)


class SampleService:
    def __init__(self, session_factory: sessionmaker[Session]):
        self.sessions = session_factory

    def create(
        self, name: str, *, sample_date: str | date | None = None,
        note: str | None = None, owner_username: str | None = None,
        visibility: str = "private",
    ) -> Sample:
        clean = self._name(name)
        parsed_date = self._date(sample_date)
        with self.sessions.begin() as session:
            if session.scalar(select(Sample.id).where(Sample.name == clean)):
                raise ValueError(f"sample already exists: {clean}")
            owner = self._owner(session, owner_username)
            value = Sample(
                name=clean,
                sample_date=parsed_date,
                note=self._note(note),
                owner_username=owner,
                visibility=self._visibility(visibility),
            )
            session.add(value)
            session.flush()
            return value

    def set_metadata(
        self, name: str, *, sample_date: str | date | None = None,
        note: str | None = None,
    ) -> Sample:
        with self.sessions.begin() as session:
            sample = self._sample(session, name)
            sample.sample_date = self._date(sample_date)
            sample.note = self._note(note)
            sample.updated_at = datetime.now(timezone.utc)
            session.flush()
            return sample

    def set_access(
        self, name: str, *, owner_username: str | None,
        visibility: str,
    ) -> Sample:
        with self.sessions.begin() as session:
            sample = self._sample(session, name)
            sample.owner_username = self._owner(session, owner_username)
            sample.visibility = self._visibility(visibility)
            sample.updated_at = datetime.now(timezone.utc)
            session.flush()
            return sample

    def delete(
        self, name: str, *, actor: str | None, reason: str | None = None,
    ) -> SampleDeletionSummary:
        """Delete a sample and its dependent state, retaining an audit record."""

        with self.sessions.begin() as session:
            sample = self._sample(session, name)
            decision = DecisionContext.resolve(
                actor=actor,
                reason=reason,
                suggested_reason=f"Deleted sample {sample.name}",
            )
            return self._delete(session, sample, decision)

    def delete_if_empty(
        self, name: str, *, actor: str | None, reason: str | None = None,
    ) -> EmptySampleDeletionSummary:
        """Atomically delete a sample only when it has no current members."""

        with self.sessions.begin() as session:
            sample = self._sample(session, name)
            member_count = self._member_count(session, sample.id)
            if member_count:
                return EmptySampleDeletionSummary(
                    name=sample.name,
                    deleted=False,
                    member_count=member_count,
                )
            decision = DecisionContext.resolve(
                actor=actor,
                reason=reason,
                suggested_reason=f"Deleted empty sample {sample.name}",
            )
            deletion = self._delete(session, sample, decision)
            return EmptySampleDeletionSummary(
                name=deletion.name,
                deleted=True,
                member_count=0,
                deletion=deletion,
            )

    @staticmethod
    def _delete(session, sample, decision) -> SampleDeletionSummary:
        member_count = SampleService._member_count(session, sample.id)
        action_count = session.scalar(
            select(func.count(SampleMembershipAction.id)).where(
                SampleMembershipAction.sample_id == sample.id
            )
        ) or 0
        grant_count = session.scalar(
            select(func.count()).select_from(SampleGrant).where(
                SampleGrant.sample_id == sample.id
            )
        ) or 0
        audit = SampleDeletion(
            sample_id=sample.id,
            name=sample.name,
            sample_date=sample.sample_date,
            note=sample.note,
            owner_username=sample.owner_username,
            visibility=sample.visibility,
            member_count=member_count,
            membership_action_count=action_count,
            grant_count=grant_count,
            actor=decision.actor,
            reason=decision.reason,
        )
        session.add(audit)
        session.flush()
        result = SampleDeletionSummary(
            deletion_id=audit.id,
            sample_id=sample.id,
            name=sample.name,
            member_count=member_count,
            membership_action_count=action_count,
            grant_count=grant_count,
            actor=decision.actor,
            reason=decision.reason,
        )
        session.execute(delete(SampleGrant).where(
            SampleGrant.sample_id == sample.id
        ))
        session.execute(delete(SampleMembershipAction).where(
            SampleMembershipAction.sample_id == sample.id
        ))
        session.delete(sample)
        return result

    def grant(self, name: str, username: str) -> SampleGrant:
        with self.sessions.begin() as session:
            sample = self._sample(session, name)
            user = self._required_user(session, username)
            if user.username == sample.owner_username:
                raise ValueError(
                    f"{user.username} is already the owner of sample "
                    f"{sample.name}"
                )
            key = (sample.id, user.username)
            if session.get(SampleGrant, key) is not None:
                raise ValueError(
                    f"{user.username} is already a collaborator on sample "
                    f"{sample.name}"
                )
            value = SampleGrant(sample_id=sample.id, username=user.username)
            session.add(value)
            session.flush()
            return value

    def revoke(self, name: str, username: str) -> None:
        with self.sessions.begin() as session:
            sample = self._sample(session, name)
            clean = str(username or "").strip()
            value = session.get(SampleGrant, (sample.id, clean))
            if value is None:
                raise KeyError(
                    f"sample access grant not found: {sample.name}: {clean}"
                )
            session.delete(value)

    def grants(self, name: str) -> list[str]:
        with self.sessions() as session:
            sample = self._sample(session, name)
            return list(session.scalars(
                select(SampleGrant.username)
                .where(SampleGrant.sample_id == sample.id)
                .order_by(SampleGrant.username)
            ))

    def list(self) -> list[SampleSummary]:
        with self.sessions() as session:
            counts = dict(session.execute(
                select(
                    SampleMembershipAction.sample_id,
                    func.count(SampleMembershipAction.id),
                )
                .where(SampleMembershipAction.id.in_(
                    select(func.max(SampleMembershipAction.id)).group_by(
                        SampleMembershipAction.sample_id,
                        SampleMembershipAction.target_id,
                    )
                ))
                .where(SampleMembershipAction.action == "add")
                .group_by(SampleMembershipAction.sample_id)
            ).all())
            return [
                SampleSummary(
                    value.id, value.name, value.sample_date, value.note,
                    value.owner_username, value.visibility,
                    counts.get(value.id, 0),
                )
                for value in session.scalars(select(Sample).order_by(Sample.name))
            ]

    @staticmethod
    def _member_count(session: Session, sample_id: int) -> int:
        latest = (
            select(
                SampleMembershipAction.target_id,
                func.max(SampleMembershipAction.id).label("action_id"),
            )
            .where(SampleMembershipAction.sample_id == sample_id)
            .group_by(SampleMembershipAction.target_id)
            .subquery()
        )
        return session.scalar(
            select(func.count())
            .select_from(latest)
            .join(
                SampleMembershipAction,
                SampleMembershipAction.id == latest.c.action_id,
            )
            .where(SampleMembershipAction.action == "add")
        ) or 0

    def add(
        self, name: str, target_reference: str | int, *,
        actor: str | None, reason: str | None = None,
    ):
        return self._action(name, target_reference, "add", actor=actor, reason=reason)

    def remove(
        self, name: str, target_reference: str | int, *,
        actor: str | None, reason: str | None = None,
    ):
        return self._action(name, target_reference, "remove", actor=actor, reason=reason)

    def members(self, name: str) -> list[Target]:
        with self.sessions() as session:
            sample = self._sample(session, name)
            return list(session.scalars(
                select(Target)
                .where(Target.id.in_(self._member_ids_query(sample.id)))
                .order_by(Target.sdbid)
            ))

    def names(self) -> list[str]:
        with self.sessions() as session:
            return list(session.scalars(select(Sample.name).order_by(Sample.name)))

    def member_ids(self, name: str) -> set[int]:
        with self.sessions() as session:
            sample = self._sample(session, name)
            return set(session.scalars(self._member_ids_query(sample.id)))

    @staticmethod
    def _member_ids_query(sample_id: int):
        latest = (
            select(func.max(SampleMembershipAction.id))
            .where(SampleMembershipAction.sample_id == sample_id)
            .group_by(SampleMembershipAction.target_id)
        )
        return (
            select(SampleMembershipAction.target_id)
            .where(
                SampleMembershipAction.id.in_(latest),
                SampleMembershipAction.action == "add",
            )
        )

    def import_members(
        self, name: str, path: str | Path, *,
        actor: str | None, reason: str | None = None,
    ) -> dict[str, int]:
        path = Path(path)
        references = sample_references(path)
        result = self.add_many(
            name, references, actor=actor, reason=reason,
            suggested_reason=(
                f"Imported members into sample {self._name(name)} from {path.name}"
            ),
        )
        return {"rows": len(references), **result}

    def add_many(
        self, name: str, target_references, *, actor: str | None,
        reason: str | None = None, suggested_reason: str | None = None,
    ) -> dict[str, int]:
        references = tuple(dict.fromkeys(
            str(value).strip() for value in target_references
            if str(value).strip()
        ))
        if not references:
            raise ValueError("at least one target is required")
        with self.sessions.begin() as session:
            sample = self._sample(session, name)
            targets = []
            for reference in references:
                target = resolve_target(session, reference)
                if target is None:
                    raise KeyError(f"target not found: {reference}")
                targets.append(target)
            decision = DecisionContext.resolve(
                actor=actor,
                reason=reason,
                suggested_reason=suggested_reason or (
                    f"Imported {len({target.id for target in targets})} "
                    f"members into sample {sample.name}"
                ),
            )
            added = skipped = 0
            unique_targets = {target.id: target for target in targets}.values()
            for target in unique_targets:
                if self._current_action(session, sample.id, target.id) == "add":
                    skipped += 1
                    continue
                session.add(SampleMembershipAction(
                    sample_id=sample.id, target_id=target.id, action="add",
                    actor=decision.actor, reason=decision.reason,
                ))
                added += 1
            return {"added": added, "skipped": skipped}

    def _action(self, name, target_reference, action, *, actor, reason):
        with self.sessions.begin() as session:
            sample = self._sample(session, name)
            target = resolve_target(session, target_reference)
            if target is None:
                raise KeyError(f"target not found: {target_reference}")
            current = self._current_action(session, sample.id, target.id)
            if current == action or (current is None and action == "remove"):
                state = "member" if action == "add" else "not a member"
                raise ValueError(f"target is already {state} of sample {sample.name}")
            decision = DecisionContext.resolve(
                actor=actor,
                reason=reason,
                suggested_reason=(
                    f"{'Added' if action == 'add' else 'Removed'} "
                    f"{target.sdbid} {'to' if action == 'add' else 'from'} "
                    f"sample {sample.name}"
                ),
            )
            value = SampleMembershipAction(
                sample_id=sample.id, target_id=target.id, action=action,
                actor=decision.actor, reason=decision.reason,
            )
            session.add(value)
            session.flush()
            return value

    @staticmethod
    def _current_action(session, sample_id, target_id):
        return session.scalar(
            select(SampleMembershipAction.action)
            .where(
                SampleMembershipAction.sample_id == sample_id,
                SampleMembershipAction.target_id == target_id,
            )
            .order_by(SampleMembershipAction.id.desc())
            .limit(1)
        )

    @staticmethod
    def _sample(session, name):
        clean = SampleService._name(name)
        value = session.scalar(select(Sample).where(Sample.name == clean))
        if value is None:
            raise KeyError(f"sample not found: {clean}")
        return value

    @staticmethod
    def _name(value):
        clean = str(value).strip()
        if not clean:
            raise ValueError("sample name is required")
        return clean

    @staticmethod
    def _date(value):
        if value is None or value == "":
            return None
        if isinstance(value, date):
            return value
        try:
            return date.fromisoformat(str(value))
        except ValueError as error:
            raise ValueError("sample date must be YYYY-MM-DD") from error

    @staticmethod
    def _note(value):
        if value is None:
            return None
        clean = str(value).strip()
        return clean or None

    @staticmethod
    def _visibility(value: str) -> str:
        clean = str(value or "").strip().lower()
        if clean not in {"private", "public"}:
            raise ValueError("sample visibility must be private or public")
        return clean

    @staticmethod
    def _required_user(session: Session, username: str) -> User:
        clean = str(username or "").strip()
        if not clean:
            raise ValueError("username is required")
        user = session.get(User, clean)
        if user is None:
            raise KeyError(f"user not found: {clean}")
        if user.disabled:
            raise ValueError(f"user is disabled: {clean}")
        return user

    @classmethod
    def _owner(cls, session: Session, username: str | None) -> str | None:
        if username is None or not str(username).strip():
            return None
        return cls._required_user(session, username).username
