"""Expose occurrence overrides to the agent's reporting surface (story #0322).

``agent_reporting_recurring_amount_overrides`` lists each upcoming override with
its date and signed amount beside the series' own, and
``agent_reporting_recurring_items`` gains ``next_amount_overridden``. The view
bodies live in ``app/reporting.py``, so this revision only drops every curated
view and creates them again from that one list, as ``0002`` and ``0003`` do.

Revision ID: 0004_override_reporting
Revises: 0003_occurrence_amount_overrides
Create Date: 2026-10-07
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
from app.reporting_legacy import create_views_sql, drop_views_sql

revision: str = "0004_override_reporting"
down_revision: str | None = "0003_occurrence_amount_overrides"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _recreate_views() -> None:
    for statement in drop_views_sql():
        op.execute(statement)
    for statement in create_views_sql(include_budget_categories=False):
        op.execute(statement)


def upgrade() -> None:
    _recreate_views()


def downgrade() -> None:
    # The views come from the code, not the revision; downgrading the schema
    # does not change which views this build defines.
    _recreate_views()
