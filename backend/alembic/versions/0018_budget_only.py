"""Bill-only allowances and dismissed occurrences (#0380)."""

from collections.abc import Sequence

from alembic import op
from app import reporting, reporting_legacy

revision: str = "0018_budget_only"
down_revision: str | None = "0017_single_labels"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.get_bind().begin_nested():
        for sql in reporting.drop_views_sql():
            op.execute(sql)
        op.execute(
            "ALTER TABLE recurring_items ADD COLUMN budget_only BOOLEAN NOT NULL "
            "DEFAULT 0 CONSTRAINT ck_budget_only_bill CHECK (budget_only IN (0, 1) AND (budget_only = 0 OR kind = 'bill'))"
        )
        for sql in reporting_legacy.create_allowance_views_sql():
            op.execute(sql)


def downgrade() -> None:
    raise NotImplementedError("Restore a backup to remove resolved allowance history")
