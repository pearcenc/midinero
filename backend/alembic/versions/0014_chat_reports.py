"""Session-owned report revisions in the application file (#0369)."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0014_chat_reports"
down_revision: str | None = "0013_budget_category"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "chat_reports",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "session_id",
            sa.Integer(),
            sa.ForeignKey("chat_sessions.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("current_revision", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("current_revision >= 0", name="ck_report_revision"),
    )
    op.create_table(
        "chat_report_revisions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "report_id",
            sa.Integer(),
            sa.ForeignKey("chat_reports.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("bytes", sa.Integer(), nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column(
            "turn_id",
            sa.Integer(),
            sa.ForeignKey("chat_turns.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("review_findings", sa.JSON(), nullable=False),
        sa.Column("render_status", sa.Text(), nullable=False, server_default="pending"),
        sa.Column("render_diagnostics", sa.JSON(), nullable=True),
        sa.Column("rendered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("report_id", "revision", name="uq_chat_report_revision"),
        sa.CheckConstraint("revision > 0", name="ck_report_revision_positive"),
        sa.CheckConstraint(
            "bytes BETWEEN 0 AND 1000000 AND bytes = length(CAST(content AS BLOB))",
            name="ck_report_content_bytes",
        ),
        sa.CheckConstraint(
            "title IS NULL OR length(title) <= 200", name="ck_report_title"
        ),
        sa.CheckConstraint(
            "render_status IN ('pending', 'ok', 'warnings', 'errors', 'blocked', 'not_rendered')",
            name="ck_report_render_status",
        ),
    )


def downgrade() -> None:
    op.drop_table("chat_report_revisions")
    op.drop_table("chat_reports")
