"""add first-class spectral products, assets, segments, and decisions

Revision ID: 0005_spectral_products
Revises: 0004_target_duplicate_reviews
"""

from alembic import op
import sqlalchemy as sa


revision = "0005_spectral_products"
down_revision = "0004_target_duplicate_reviews"
branch_labels = None
depends_on = None


def _indexes(table: str, *columns: str) -> None:
    for column in columns:
        op.create_index(f"ix_{table}_{column}", table, [column])


def upgrade():
    op.create_table(
        "spectrum_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("target_id", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("release", sa.String(100), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False),
        sa.Column("query_ra_deg", sa.Float(), nullable=False),
        sa.Column("query_dec_deg", sa.Float(), nullable=False),
        sa.Column("query_epoch", sa.Float(), nullable=False),
        sa.Column("query_radius_arcsec", sa.Float(), nullable=False),
        sa.Column("product_count", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("request_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(["target_id"], ["targets.id"]),
    )
    _indexes("spectrum_runs", "target_id", "provider", "status")

    op.create_table(
        "spectral_products",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("release", sa.String(100), nullable=False),
        sa.Column("product_key", sa.String(300), nullable=False),
        sa.Column("source_id", sa.String(200), nullable=False),
        sa.Column("instrument", sa.String(80), nullable=False),
        sa.Column("mode", sa.String(100)),
        sa.Column("observation_id", sa.String(160)),
        sa.Column("target_name", sa.String(200)),
        sa.Column("ra_deg", sa.Float()),
        sa.Column("dec_deg", sa.Float()),
        sa.Column("observed_at", sa.DateTime(timezone=True)),
        sa.Column("bibcode", sa.String(30)),
        sa.Column("source_url", sa.Text()),
        sa.Column("access_url", sa.Text()),
        sa.Column("metadata_json", sa.Text(), nullable=False),
        sa.Column("included", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("provider", "release", "product_key"),
    )
    _indexes("spectral_products", "provider", "source_id", "observation_id")

    op.create_table(
        "spectrum_run_products",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("separation_arcsec", sa.Float()),
        sa.Column("score", sa.Float()),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["spectrum_runs.id"]),
        sa.ForeignKeyConstraint(["product_id"], ["spectral_products.id"]),
        sa.UniqueConstraint("run_id", "product_id"),
    )
    _indexes("spectrum_run_products", "run_id", "product_id")

    op.create_table(
        "spectral_assets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("format", sa.String(80), nullable=False),
        sa.Column("asset_key", sa.Text(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("media_type", sa.String(120)),
        sa.Column("source_url", sa.Text()),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("validated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["product_id"], ["spectral_products.id"]),
        sa.UniqueConstraint("product_id"),
        sa.UniqueConstraint("asset_key"),
    )
    _indexes("spectral_assets", "product_id", "sha256")

    op.create_table(
        "spectral_segments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("segment_key", sa.String(100), nullable=False),
        sa.Column("wavelength_min_um", sa.Float()),
        sa.Column("wavelength_max_um", sa.Float()),
        sa.Column("point_count", sa.Integer()),
        sa.Column("resolving_power", sa.Float()),
        sa.Column("aperture_json", sa.Text()),
        sa.Column("metadata_json", sa.Text(), nullable=False),
        sa.Column("contributors_overridden", sa.Boolean(), nullable=False),
        sa.Column("included_override", sa.Boolean()),
        sa.ForeignKeyConstraint(["product_id"], ["spectral_products.id"]),
        sa.UniqueConstraint("product_id", "segment_key"),
    )
    _indexes("spectral_segments", "product_id")

    op.create_table(
        "spectral_product_associations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=False),
        sa.Column("method", sa.String(40), nullable=False),
        sa.Column("note", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["product_id"], ["spectral_products.id"]),
        sa.ForeignKeyConstraint(["target_id"], ["targets.id"]),
        sa.UniqueConstraint("product_id"),
    )
    _indexes("spectral_product_associations", "product_id", "target_id")

    op.create_table(
        "spectral_product_association_actions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column("method", sa.String(40), nullable=False),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "action IN ('assign', 'unassign')",
            name="ck_spectral_product_association_action",
        ),
        sa.ForeignKeyConstraint(["product_id"], ["spectral_products.id"]),
        sa.ForeignKeyConstraint(["target_id"], ["targets.id"]),
    )
    _indexes(
        "spectral_product_association_actions", "product_id", "target_id",
    )

    op.create_table(
        "spectral_product_contributors",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=False),
        sa.Column("method", sa.String(40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["product_id"], ["spectral_products.id"]),
        sa.ForeignKeyConstraint(["target_id"], ["targets.id"]),
        sa.UniqueConstraint("product_id", "target_id"),
    )
    _indexes("spectral_product_contributors", "product_id", "target_id")

    op.create_table(
        "spectral_product_contributor_actions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column("method", sa.String(40), nullable=False),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "action IN ('assign', 'unassign')",
            name="ck_spectral_product_contributor_action",
        ),
        sa.ForeignKeyConstraint(["product_id"], ["spectral_products.id"]),
        sa.ForeignKeyConstraint(["target_id"], ["targets.id"]),
    )
    _indexes(
        "spectral_product_contributor_actions", "product_id", "target_id",
    )

    op.create_table(
        "spectral_segment_contributors",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("segment_id", sa.Integer(), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=False),
        sa.Column("method", sa.String(40), nullable=False),
        sa.ForeignKeyConstraint(["segment_id"], ["spectral_segments.id"]),
        sa.ForeignKeyConstraint(["target_id"], ["targets.id"]),
        sa.UniqueConstraint("segment_id", "target_id"),
    )
    _indexes("spectral_segment_contributors", "segment_id", "target_id")

    op.create_table(
        "spectral_segment_contributor_actions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("segment_id", sa.Integer(), nullable=False),
        sa.Column("target_id", sa.Integer()),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column("method", sa.String(40), nullable=False),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "action IN ('assign', 'unassign', 'inherit')",
            name="ck_spectral_segment_contributor_action",
        ),
        sa.ForeignKeyConstraint(["segment_id"], ["spectral_segments.id"]),
        sa.ForeignKeyConstraint(["target_id"], ["targets.id"]),
    )
    _indexes(
        "spectral_segment_contributor_actions", "segment_id", "target_id",
    )

    op.create_table(
        "spectral_product_eligibility_actions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("included", sa.Boolean(), nullable=False),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["product_id"], ["spectral_products.id"]),
    )
    _indexes("spectral_product_eligibility_actions", "product_id")

    op.create_table(
        "spectral_segment_eligibility_actions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("segment_id", sa.Integer(), nullable=False),
        sa.Column("included", sa.Boolean()),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["segment_id"], ["spectral_segments.id"]),
    )
    _indexes("spectral_segment_eligibility_actions", "segment_id")


def downgrade():
    raise NotImplementedError("development schema migrations are forward-only")
