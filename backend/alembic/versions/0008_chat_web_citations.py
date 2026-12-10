"""Keep structured web citations on assistant messages (#0335)."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008_chat_web_citations"
down_revision: str | None = "0007_hosted_web_search"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("chat_messages", sa.Column("web_citations", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("chat_messages", "web_citations")
