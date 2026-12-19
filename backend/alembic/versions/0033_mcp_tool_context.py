"""Distinguish MCP tool audit and report owners from browser chats (#0480)."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0033_mcp_tool_context"
down_revision: str | None = "0032_one_money_import"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "chat_sessions",
        sa.Column("mcp", sa.Boolean(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    owners = op.get_bind().scalar(
        sa.text("SELECT count(*) FROM chat_sessions WHERE mcp = 1")
    )
    if owners:
        raise NotImplementedError(
            "The MCP audit context cannot be discarded; restore a backup"
        )
    op.drop_column("chat_sessions", "mcp")
