"""add local spectral observation discovery index

Revision ID: 0006_spectral_observation_index
Revises: 0005_spectral_products
"""

from alembic import op
import sqlalchemy as sa


revision = "0006_spectral_observation_index"
down_revision = "0005_spectral_products"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "spectral_observation_index",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("release", sa.String(100), nullable=False),
        sa.Column("observation_key", sa.String(160), nullable=False),
        sa.Column("instrument", sa.String(80), nullable=False),
        sa.Column("mode", sa.String(100), nullable=False),
        sa.Column("target_name", sa.String(200)),
        sa.Column("ra_deg", sa.Float(), nullable=False),
        sa.Column("dec_deg", sa.Float(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True)),
        sa.Column("source_url", sa.Text()),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("metadata_json", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("indexed_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("provider", "release", "observation_key"),
    )
    for column in (
        "provider", "observation_key", "dec_deg", "observed_at",
    ):
        op.create_index(
            f"ix_spectral_observation_index_{column}",
            "spectral_observation_index",
            [column],
        )
    op.create_index(
        "ix_spectral_observation_index_provider_dec_ra",
        "spectral_observation_index",
        ["provider", "dec_deg", "ra_deg"],
    )


def downgrade():
    raise NotImplementedError("development schema migrations are forward-only")
