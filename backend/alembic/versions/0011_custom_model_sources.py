"""Store custom endpoint metadata and active source, never tokens (#0358)."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0011_custom_model_sources"
down_revision: str | None = "0010_owned_codex_home"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "application_settings",
        sa.Column(
            "active_model_source",
            sa.Text(),
            nullable=False,
            server_default="codex",
        ),
    )
    op.add_column(
        "application_settings",
        sa.Column(
            "custom_model_sources",
            sa.Text(),
            nullable=False,
            server_default="{}",
        ),
    )


def downgrade() -> None:
    op.drop_column("application_settings", "custom_model_sources")
    op.drop_column("application_settings", "active_model_source")
