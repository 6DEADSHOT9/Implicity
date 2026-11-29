"""Add the Agent's record of Hermes sessions still to be deleted."""

import sqlalchemy as sa
from alembic import op

revision = "0007_pending_hermes_deletions"
down_revision = "0006_consent"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pending_hermes_deletions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("session_id", sa.String(), nullable=True),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("pending_hermes_deletions")
