"""add a bounding-box index for target spatial candidates

Revision ID: 0010_target_spatial_index
Revises: 0009_sample_deletions
"""

from alembic import op


revision = "0010_target_spatial_index"
down_revision = "0009_sample_deletions"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index(
        "ix_targets_dec_ra",
        "targets",
        ["dec2000_deg", "ra2000_deg"],
    )


def downgrade():
    raise NotImplementedError("development schema migrations are forward-only")
