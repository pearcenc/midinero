"""Keep container MCP access and its bearer verifier in SQLite (#0481)."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0034_mcp_access"
down_revision: str | None = "0033_mcp_tool_context"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "mcp_access",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("generation", sa.Uuid(), nullable=False),
        sa.Column("verifier", sa.LargeBinary(32), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("id = 1", name="ck_mcp_access_singleton"),
    )


def downgrade() -> None:
    op.drop_table("mcp_access")
