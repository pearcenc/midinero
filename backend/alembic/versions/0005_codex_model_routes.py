"""Model routes over the Codex profile (story #0326).

The provider, its base URL and the credential now come from the user's Codex
profile, so ``deepinfra_base_url`` is dropped and ``deepinfra_model`` /
``deepinfra_research_model`` become ``chat_model`` / ``research_model``, both
empty by default: an override of the profile's ``model``, not a second copy of
it. The old values are DeepInfra model names no Codex provider serves, so they
are not carried over.

``application_settings`` is rebuilt (batch mode), whose closing ``RENAME``
re-parses every view, so the curated views are dropped first and recreated
last, as ``0003`` does.

Revision ID: 0005_codex_model_routes
Revises: 0004_override_reporting
Create Date: 2026-10-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.reporting_legacy import create_views_sql, drop_views_sql

revision: str = "0005_codex_model_routes"
down_revision: str | None = "0004_override_reporting"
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
        batch.drop_column("deepinfra_base_url")
        batch.drop_column("deepinfra_model")
        batch.drop_column("deepinfra_research_model")
        batch.add_column(
            sa.Column("chat_model", sa.Text(), server_default="", nullable=False)
        )
        batch.add_column(
            sa.Column("research_model", sa.Text(), server_default="", nullable=False)
        )
    _create_views()


def downgrade() -> None:
    _drop_views()
    with op.batch_alter_table("application_settings") as batch:
        batch.drop_column("chat_model")
        batch.drop_column("research_model")
        batch.add_column(
            sa.Column(
                "deepinfra_base_url",
                sa.Text(),
                server_default="https://api.deepinfra.com/v1/openai",
                nullable=False,
            )
        )
        batch.add_column(
            sa.Column(
                "deepinfra_model",
                sa.Text(),
                server_default="deepseek-ai/DeepSeek-V4-Flash-0731",
                nullable=False,
            )
        )
        batch.add_column(
            sa.Column(
                "deepinfra_research_model",
                sa.Text(),
                server_default="",
                nullable=False,
            )
        )
    _create_views()
