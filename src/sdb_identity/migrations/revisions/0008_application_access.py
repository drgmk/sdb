"""store application users and sample access policy

Revision ID: 0008_application_access
Revises: 0007_spectrum_run_observations
"""

from alembic import op
import sqlalchemy as sa


revision = "0008_application_access"
down_revision = "0007_spectrum_run_observations"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "users",
        sa.Column("username", sa.String(length=200), primary_key=True),
        sa.Column("is_admin", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("disabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    # SQLite's batch-table replacement cannot rename the copied table while
    # schema views still refer to the temporarily absent ``samples`` table.
    op.execute("DROP VIEW sample_summary")
    op.execute("DROP VIEW current_sample_memberships")
    with op.batch_alter_table("samples") as batch:
        batch.add_column(sa.Column("owner_username", sa.String(length=200)))
        batch.add_column(
            sa.Column(
                "visibility", sa.String(length=10), nullable=False,
                server_default="private",
            )
        )
        batch.create_foreign_key(
            "fk_samples_owner_username_users",
            "users", ["owner_username"], ["username"],
        )
        batch.create_index(
            "ix_samples_owner_username", ["owner_username"], unique=False,
        )
    op.create_table(
        "sample_grants",
        sa.Column("sample_id", sa.Integer(), nullable=False),
        sa.Column("username", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["sample_id"], ["samples.id"]),
        sa.ForeignKeyConstraint(["username"], ["users.username"]),
        sa.PrimaryKeyConstraint("sample_id", "username"),
    )
    op.execute(
        "CREATE VIEW current_sample_memberships AS "
        "SELECT a.id AS action_id, a.sample_id, s.name AS sample_name, "
        "a.target_id, t.sdbid, a.actor, a.reason, a.created_at "
        "FROM sample_membership_actions a "
        "JOIN samples s ON s.id=a.sample_id "
        "JOIN targets t ON t.id=a.target_id "
        "WHERE a.action='add' AND a.id=(SELECT MAX(x.id) "
        "FROM sample_membership_actions x "
        "WHERE x.sample_id=a.sample_id AND x.target_id=a.target_id)"
    )
    op.execute(
        "CREATE VIEW sample_summary AS "
        "SELECT s.id, s.name, s.sample_date, s.note, s.owner_username, "
        "s.visibility, s.created_at, s.updated_at, COUNT(m.target_id) AS member_count "
        "FROM samples s LEFT JOIN current_sample_memberships m ON m.sample_id=s.id "
        "GROUP BY s.id, s.name, s.sample_date, s.note, s.owner_username, "
        "s.visibility, s.created_at, s.updated_at"
    )


def downgrade():
    raise NotImplementedError("development schema migrations are forward-only")
