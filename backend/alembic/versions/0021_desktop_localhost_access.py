"""Persist desktop localhost token and port preferences (#0389)."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0021_desktop_localhost_access"
down_revision: str | None = "0020_transfer_without_payee"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "application_settings",
        sa.Column(
            "desktop_token_required",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    op.add_column(
        "application_settings",
        sa.Column("desktop_port", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("application_settings", "desktop_port")
    op.drop_column("application_settings", "desktop_token_required")
