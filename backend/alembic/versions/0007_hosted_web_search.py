"""Hosted web search replaces Tavily (story #0329).

The provider runs the search and returns its results inside the model's own
response, so the backend can no longer cap a search's results:
``tavily_max_results`` is dropped. ``web_search_max_uses`` bounds the searches
in one chat turn (default 3) and ``web_search_live`` chooses live pages over the
provider's cached index (default off, Codex's ``cached`` mode).

Dropping a column rebuilds ``application_settings`` (batch mode), whose closing
``RENAME`` re-parses every view, so the curated views are dropped first and
recreated last, as ``0005`` does.

Revision ID: 0007_hosted_web_search
Revises: 0006_reasoning_effort_per_route
Create Date: 2026-10-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.reporting_legacy import create_views_sql, drop_views_sql

revision: str = "0007_hosted_web_search"
down_revision: str | None = "0006_reasoning_effort_per_route"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _drop_views() -> None:
    for statement in drop_views_sql():
        op.execute(statement)


def _create_views() -> None:
    for statement in create_views_sql(include_budget_categories=False):
        op.execute(statement)


def upgrade() -> None:
    _drop_views()
    with op.batch_alter_table("application_settings") as batch:
        batch.drop_column("tavily_max_results")
        batch.add_column(
            sa.Column(
                "web_search_max_uses", sa.Integer(), server_default="3", nullable=False
            )
        )
        batch.add_column(
            sa.Column(
                "web_search_live",
                sa.Boolean(),
                server_default=sa.false(),
                nullable=False,
            )
        )
    _create_views()


def downgrade() -> None:
    _drop_views()
    with op.batch_alter_table("application_settings") as batch:
        batch.drop_column("web_search_max_uses")
        batch.drop_column("web_search_live")
        batch.add_column(
            sa.Column(
                "tavily_max_results", sa.Integer(), server_default="5", nullable=False
            )
        )
    _create_views()
