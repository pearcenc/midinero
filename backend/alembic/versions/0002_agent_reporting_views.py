"""The agent's curated reporting views (story #0304).

The `agent_reporting` schema, its `security_barrier` views, its
`SECURITY DEFINER forecast()` and the `midinero_ro` login were PostgreSQL
privileges, and #0303 removed all of them with the cutover. What replaces the
schema is a name prefix and a set of views; what replaces the role and the
grants is the authorizer in `app/reporting.py`. The view bodies live there too,
so the relation list the validator checks, the list the authorizer allows, and
the list this migration creates are one list.

This is also the first revision after the squashed baseline, which is the
property #0303 asked for: a chain that can *extend* the baseline rather than
replace it.

Revision ID: 0002_agent_reporting_views
Revises: 0001_baseline
Create Date: 2026-09-13
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
from app.reporting_legacy import create_views_sql, drop_views_sql

revision: str = "0002_agent_reporting_views"
down_revision: str | None = "0001_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for statement in create_views_sql(include_budget_categories=False):
        op.execute(statement)


def downgrade() -> None:
    for statement in drop_views_sql():
        op.execute(statement)
