"""Persist privacy masking independently of the desktop origin (#0372)."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0015_privacy_mask"
down_revision: str | None = "0014_chat_reports"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "application_settings",
        sa.Column(
            "mask_amounts", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )


def downgrade() -> None:
    op.drop_column("application_settings", "mask_amounts")
