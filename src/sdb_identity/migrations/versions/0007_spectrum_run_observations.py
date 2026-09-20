"""retain indexed observations encountered by spectral discovery runs

Revision ID: 0007_spectrum_run_observations
Revises: 0006_spectral_observation_index
"""

from alembic import op
import sqlalchemy as sa


revision = "0007_spectrum_run_observations"
down_revision = "0006_spectral_observation_index"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "spectrum_run_observations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("observation_index_id", sa.Integer(), nullable=False),
        sa.Column("separation_arcsec", sa.Float(), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["spectrum_runs.id"]),
        sa.ForeignKeyConstraint(
            ["observation_index_id"], ["spectral_observation_index.id"],
        ),
        sa.UniqueConstraint("run_id", "observation_index_id"),
    )
    op.create_index(
        "ix_spectrum_run_observations_run_id",
        "spectrum_run_observations",
        ["run_id"],
    )
    op.create_index(
        "ix_spectrum_run_observations_observation_index_id",
        "spectrum_run_observations",
        ["observation_index_id"],
    )


def downgrade():
    raise NotImplementedError("development schema migrations are forward-only")
