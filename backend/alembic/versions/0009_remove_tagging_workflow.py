"""Remove the retired chat tagging sequence state (#0347)."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app import reporting_legacy

revision: str = "0009_remove_tagging_workflow"
down_revision: str | None = "0008_chat_web_citations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column("chat_sessions", "tagging_workflow")
    name = "agent_reporting_latest_import_tag_evidence"
    statement = next(
        sql
        for sql in reporting_legacy.create_views_sql()
        if sql.startswith(f"CREATE VIEW {name} AS")
    )
    op.execute(f"DROP VIEW IF EXISTS {name}")
    op.execute(statement)


def downgrade() -> None:
    op.add_column(
        "chat_sessions", sa.Column("tagging_workflow", sa.JSON(), nullable=True)
    )
