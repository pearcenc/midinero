"""Explicit bank destination for recurring transfers (#0387)."""

from collections.abc import Sequence

from alembic import op
from app import reporting

revision: str = "0019_recurring_transfers"
down_revision: str | None = "0018_budget_only"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.get_bind().begin_nested():
        op.execute(
            "ALTER TABLE recurring_items ADD COLUMN to_account_id INTEGER "
            "REFERENCES accounts(id) "
            "CONSTRAINT ck_recurring_transfer CHECK (to_account_id IS NULL OR "
            "(to_account_id != account_id AND kind = 'bill' AND budget_only = 0))"
        )
        for sql in reporting.drop_views_sql():
            op.execute(sql)
        for sql in reporting.create_views_sql():
            op.execute(sql)


def downgrade() -> None:
    raise NotImplementedError(
        "Restore a backup to remove recurring transfer destinations"
    )
