"""A reasoning effort per model route (story #0330).

``chat_reasoning_effort``, ``research_reasoning_effort`` and
``purchase_classifier_reasoning_effort`` are empty by default: empty sends the
Codex profile's ``model_reasoning_effort``. Adding a column does not rebuild the
table, so only the downgrade (a batch rebuild) drops and recreates the views.

Revision ID: 0006_reasoning_effort_per_route
Revises: 0005_codex_model_routes
Create Date: 2026-10-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.reporting_legacy import create_views_sql, drop_views_sql

revision: str = "0006_reasoning_effort_per_route"
down_revision: str | None = "0005_codex_model_routes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = (
    "chat_reasoning_effort",
    "research_reasoning_effort",
    "purchase_classifier_reasoning_effort",
)


def upgrade() -> None:
    for name in _COLUMNS:
        op.add_column(
            "application_settings",
            sa.Column(name, sa.Text(), server_default="", nullable=False),
        )


def downgrade() -> None:
    for statement in drop_views_sql():
        op.execute(statement)
    with op.batch_alter_table("application_settings") as batch:
        for name in _COLUMNS:
            batch.drop_column(name)
    for statement in create_views_sql(include_budget_categories=False):
        op.execute(statement)
