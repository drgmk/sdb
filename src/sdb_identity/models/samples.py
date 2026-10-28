from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .base import AuditedActionMixin, Base, utcnow


class Sample(Base):
    __tablename__ = "samples"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    sample_date: Mapped[date | None] = mapped_column(Date)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    owner_username: Mapped[str | None] = mapped_column(
        ForeignKey("users.username"), nullable=True, index=True,
    )
    visibility: Mapped[str] = mapped_column(
        String(10), default="private", nullable=False,
    )


class SampleMembershipAction(AuditedActionMixin, Base):
    __tablename__ = "sample_membership_actions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sample_id: Mapped[int] = mapped_column(ForeignKey("samples.id"), nullable=False, index=True)
    target_id: Mapped[int] = mapped_column(ForeignKey("targets.id"), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(10), nullable=False)


class SampleGrant(Base):
    __tablename__ = "sample_grants"

    sample_id: Mapped[int] = mapped_column(
        ForeignKey("samples.id"), primary_key=True,
    )
    username: Mapped[str] = mapped_column(
        ForeignKey("users.username"), primary_key=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False,
    )


class SampleDeletion(AuditedActionMixin, Base):
    """Compact audit record retained after a sample is deleted."""

    __tablename__ = "sample_deletions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sample_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    sample_date: Mapped[date | None] = mapped_column(Date)
    note: Mapped[str | None] = mapped_column(Text)
    owner_username: Mapped[str | None] = mapped_column(String(200))
    visibility: Mapped[str] = mapped_column(String(10), nullable=False)
    member_count: Mapped[int] = mapped_column(Integer, nullable=False)
    membership_action_count: Mapped[int] = mapped_column(Integer, nullable=False)
    grant_count: Mapped[int] = mapped_column(Integer, nullable=False)
