"""Add the memory module's consent table: the three onboarding choices."""

import sqlalchemy as sa
from alembic import op

revision = "0006_consent"
down_revision = "0005_message_conversation_id"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "consent",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("session_id", sa.String(), nullable=True),
        sa.Column("data", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("consent")
