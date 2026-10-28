"""retain compact audit records for deleted samples

Revision ID: 0009_sample_deletions
Revises: 0008_application_access
"""

from alembic import op
import sqlalchemy as sa


revision = "0009_sample_deletions"
down_revision = "0008_application_access"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "sample_deletions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("sample_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("sample_date", sa.Date()),
        sa.Column("note", sa.Text()),
        sa.Column("owner_username", sa.String(length=200)),
        sa.Column("visibility", sa.String(length=10), nullable=False),
        sa.Column("member_count", sa.Integer(), nullable=False),
        sa.Column("membership_action_count", sa.Integer(), nullable=False),
        sa.Column("grant_count", sa.Integer(), nullable=False),
        sa.Column("actor", sa.String(length=100), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_sample_deletions_sample_id", "sample_deletions", ["sample_id"]
    )
    op.create_index(
        "ix_sample_deletions_name", "sample_deletions", ["name"]
    )


def downgrade():
    raise NotImplementedError("development schema migrations are forward-only")
