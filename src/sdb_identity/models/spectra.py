from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, Float, ForeignKey, Index, Integer,
    String, Text, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .base import AuditedActionMixin, Base, utcnow


class SpectralObservationIndex(Base):
    """Compact provider observation metadata used before product acquisition."""

    __tablename__ = "spectral_observation_index"
    __table_args__ = (
        UniqueConstraint("provider", "release", "observation_key"),
        Index(
            "ix_spectral_observation_index_provider_dec_ra",
            "provider", "dec_deg", "ra_deg",
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(
        String(40), nullable=False, index=True,
    )
    release: Mapped[str] = mapped_column(String(100), nullable=False)
    observation_key: Mapped[str] = mapped_column(
        String(160), nullable=False, index=True,
    )
    instrument: Mapped[str] = mapped_column(String(80), nullable=False)
    mode: Mapped[str] = mapped_column(String(100), nullable=False)
    target_name: Mapped[str | None] = mapped_column(String(200))
    ra_deg: Mapped[float] = mapped_column(Float, nullable=False)
    dec_deg: Mapped[float] = mapped_column(Float, nullable=False, index=True)
    observed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True,
    )
    source_url: Mapped[str | None] = mapped_column(Text)
    source_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    metadata_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    indexed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False,
    )


class SpectrumRun(Base):
    """One provider query made around one target."""

    __tablename__ = "spectrum_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    target_id: Mapped[int] = mapped_column(
        ForeignKey("targets.id"), nullable=False, index=True,
    )
    provider: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    release: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    query_ra_deg: Mapped[float] = mapped_column(Float, nullable=False)
    query_dec_deg: Mapped[float] = mapped_column(Float, nullable=False)
    query_epoch: Mapped[float] = mapped_column(Float, nullable=False)
    query_radius_arcsec: Mapped[float] = mapped_column(Float, nullable=False)
    product_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    request_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False,
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SpectrumRunObservation(Base):
    """Immutable encounter of an indexed observation in a target search."""

    __tablename__ = "spectrum_run_observations"
    __table_args__ = (UniqueConstraint("run_id", "observation_index_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("spectrum_runs.id"), nullable=False, index=True,
    )
    observation_index_id: Mapped[int] = mapped_column(
        ForeignKey("spectral_observation_index.id"),
        nullable=False,
        index=True,
    )
    separation_arcsec: Mapped[float] = mapped_column(Float, nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False,
    )


class SpectralProduct(Base):
    """A canonical provider-native reduced spectral product."""

    __tablename__ = "spectral_products"
    __table_args__ = (
        UniqueConstraint("provider", "release", "product_key"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    release: Mapped[str] = mapped_column(String(100), nullable=False)
    product_key: Mapped[str] = mapped_column(String(300), nullable=False)
    source_id: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    instrument: Mapped[str] = mapped_column(String(80), nullable=False)
    mode: Mapped[str | None] = mapped_column(String(100))
    observation_id: Mapped[str | None] = mapped_column(String(160), index=True)
    target_name: Mapped[str | None] = mapped_column(String(200))
    ra_deg: Mapped[float | None] = mapped_column(Float)
    dec_deg: Mapped[float | None] = mapped_column(Float)
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bibcode: Mapped[str | None] = mapped_column(String(30))
    source_url: Mapped[str | None] = mapped_column(Text)
    access_url: Mapped[str | None] = mapped_column(Text)
    metadata_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    included: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False,
    )


class SpectrumRunProduct(Base):
    """Immutable encounter of a canonical product in a provider query."""

    __tablename__ = "spectrum_run_products"
    __table_args__ = (UniqueConstraint("run_id", "product_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("spectrum_runs.id"), nullable=False, index=True,
    )
    product_id: Mapped[int] = mapped_column(
        ForeignKey("spectral_products.id"), nullable=False, index=True,
    )
    separation_arcsec: Mapped[float | None] = mapped_column(Float)
    score: Mapped[float | None] = mapped_column(Float)
    payload_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False,
    )


class SpectralAsset(Base):
    """Checksum-backed file in the configured SDB asset store."""

    __tablename__ = "spectral_assets"
    __table_args__ = (UniqueConstraint("product_id"), UniqueConstraint("asset_key"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("spectral_products.id"), nullable=False, index=True,
    )
    format: Mapped[str] = mapped_column(String(80), nullable=False)
    asset_key: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    media_type: Mapped[str | None] = mapped_column(String(120))
    source_url: Mapped[str | None] = mapped_column(Text)
    acquired_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False,
    )
    validated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False,
    )


class SpectralSegment(Base):
    """A reader-visible, independently calibrated part of a product."""

    __tablename__ = "spectral_segments"
    __table_args__ = (UniqueConstraint("product_id", "segment_key"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("spectral_products.id"), nullable=False, index=True,
    )
    segment_key: Mapped[str] = mapped_column(String(100), nullable=False)
    wavelength_min_um: Mapped[float | None] = mapped_column(Float)
    wavelength_max_um: Mapped[float | None] = mapped_column(Float)
    point_count: Mapped[int | None] = mapped_column(Integer)
    resolving_power: Mapped[float | None] = mapped_column(Float)
    aperture_json: Mapped[str | None] = mapped_column(Text)
    metadata_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    contributors_overridden: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False,
    )
    included_override: Mapped[bool | None] = mapped_column(Boolean)


class SpectralProductAssociation(Base):
    """Current observation-scope association for a product."""

    __tablename__ = "spectral_product_associations"
    __table_args__ = (UniqueConstraint("product_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("spectral_products.id"), nullable=False, index=True,
    )
    target_id: Mapped[int] = mapped_column(
        ForeignKey("targets.id"), nullable=False, index=True,
    )
    method: Mapped[str] = mapped_column(String(40), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False,
    )


class SpectralProductAssociationAction(AuditedActionMixin, Base):
    __tablename__ = "spectral_product_association_actions"
    __table_args__ = (CheckConstraint(
        "action IN ('assign', 'unassign')",
        name="ck_spectral_product_association_action",
    ),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("spectral_products.id"), nullable=False, index=True,
    )
    target_id: Mapped[int] = mapped_column(
        ForeignKey("targets.id"), nullable=False, index=True,
    )
    action: Mapped[str] = mapped_column(String(20), nullable=False)
    method: Mapped[str] = mapped_column(String(40), nullable=False)


class SpectralProductContributor(Base):
    __tablename__ = "spectral_product_contributors"
    __table_args__ = (UniqueConstraint("product_id", "target_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("spectral_products.id"), nullable=False, index=True,
    )
    target_id: Mapped[int] = mapped_column(
        ForeignKey("targets.id"), nullable=False, index=True,
    )
    method: Mapped[str] = mapped_column(String(40), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False,
    )


class SpectralProductContributorAction(AuditedActionMixin, Base):
    __tablename__ = "spectral_product_contributor_actions"
    __table_args__ = (CheckConstraint(
        "action IN ('assign', 'unassign')",
        name="ck_spectral_product_contributor_action",
    ),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("spectral_products.id"), nullable=False, index=True,
    )
    target_id: Mapped[int] = mapped_column(
        ForeignKey("targets.id"), nullable=False, index=True,
    )
    action: Mapped[str] = mapped_column(String(20), nullable=False)
    method: Mapped[str] = mapped_column(String(40), nullable=False)


class SpectralSegmentContributor(Base):
    __tablename__ = "spectral_segment_contributors"
    __table_args__ = (UniqueConstraint("segment_id", "target_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    segment_id: Mapped[int] = mapped_column(
        ForeignKey("spectral_segments.id"), nullable=False, index=True,
    )
    target_id: Mapped[int] = mapped_column(
        ForeignKey("targets.id"), nullable=False, index=True,
    )
    method: Mapped[str] = mapped_column(String(40), nullable=False)


class SpectralSegmentContributorAction(AuditedActionMixin, Base):
    __tablename__ = "spectral_segment_contributor_actions"
    __table_args__ = (CheckConstraint(
        "action IN ('assign', 'unassign', 'inherit')",
        name="ck_spectral_segment_contributor_action",
    ),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    segment_id: Mapped[int] = mapped_column(
        ForeignKey("spectral_segments.id"), nullable=False, index=True,
    )
    target_id: Mapped[int | None] = mapped_column(
        ForeignKey("targets.id"), index=True,
    )
    action: Mapped[str] = mapped_column(String(20), nullable=False)
    method: Mapped[str] = mapped_column(String(40), nullable=False)


class SpectralProductEligibilityAction(AuditedActionMixin, Base):
    __tablename__ = "spectral_product_eligibility_actions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("spectral_products.id"), nullable=False, index=True,
    )
    included: Mapped[bool] = mapped_column(Boolean, nullable=False)


class SpectralSegmentEligibilityAction(AuditedActionMixin, Base):
    __tablename__ = "spectral_segment_eligibility_actions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    segment_id: Mapped[int] = mapped_column(
        ForeignKey("spectral_segments.id"), nullable=False, index=True,
    )
    included: Mapped[bool | None] = mapped_column(Boolean)
