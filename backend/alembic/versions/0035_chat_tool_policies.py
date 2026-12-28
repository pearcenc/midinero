"""Persist scoped tool policies and their audit events (#0486)."""

import sqlalchemy as sa

from alembic import op

revision = "0035_chat_tool_policies"
down_revision = "0034_mcp_access"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "chat_tool_policies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("binding", sa.Text(), nullable=False),
        sa.Column("service_id", sa.Text(), nullable=False),
        sa.Column("revision", sa.Text(), nullable=False),
        sa.Column("tool", sa.Text(), nullable=False),
        sa.Column("chat_scope", sa.Integer(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.UniqueConstraint("binding", "service_id", "revision", "tool", "chat_scope"),
        sa.CheckConstraint("mode IN ('prompt', 'session', 'always')"),
    )
    op.create_index(
        "ix_chat_tool_policies_chat_scope", "chat_tool_policies", ["chat_scope"]
    )
    op.create_table(
        "chat_tool_policy_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "session_id",
            sa.Integer(),
            sa.ForeignKey("chat_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("change", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_chat_tool_policy_events_session_id",
        "chat_tool_policy_events",
        ["session_id"],
    )


def downgrade() -> None:
    op.drop_table("chat_tool_policy_events")
    op.drop_table("chat_tool_policies")
