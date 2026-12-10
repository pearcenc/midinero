"""One explicit budget allocation, independent of ordinary tags (#0365)."""

from collections.abc import Sequence

from alembic import op
from app.reporting_legacy import create_views_sql, drop_views_sql

revision: str = "0013_budget_category"
down_revision: str | None = "0012_recurring_anchor"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for sql in drop_views_sql():
        op.execute(sql)
    for table in ("ledger_entries", "recurring_items"):
        op.execute(
            f"ALTER TABLE {table} ADD COLUMN budget_category_id INTEGER REFERENCES tags(id) ON DELETE SET NULL"
        )
    for sql in create_views_sql():
        op.execute(sql)


def downgrade() -> None:
    for sql in drop_views_sql():
        op.execute(sql)
    for table in ("ledger_entries", "recurring_items"):
        op.drop_column(table, "budget_category_id")
    for sql in create_views_sql(include_budget_categories=False):
        op.execute(sql)
