"""Add the App's list of temporary chats the Agent has not yet taken over."""

import sqlalchemy as sa
from alembic import op

revision = "0008_pending_agent_handoffs"
down_revision = "0007_pending_hermes_deletions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pending_agent_handoffs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("session_id", sa.String(), nullable=True),
        sa.Column("data", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("pending_agent_handoffs")
