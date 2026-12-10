"""Transfers have accounts and no payee (#0387)."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app import reporting

revision: str = "0020_transfer_without_payee"
down_revision: str | None = "0019_recurring_transfers"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Batch replacement must not cascade-delete occurrence history (#0387).
    with op.get_context().autocommit_block():
        op.execute("PRAGMA foreign_keys=OFF")
    try:
        with op.get_bind().begin_nested():
            for sql in reporting.drop_views_sql():
                op.execute(sql)
            with op.batch_alter_table(
                "recurring_items",
                recreate="always",
                reflect_args=[
                    sa.Column(
                        "label_id",
                        sa.Integer(),
                        sa.ForeignKey("labels.id", ondelete="SET NULL"),
                    )
                ],
            ) as batch:
                batch.alter_column(
                    "payee_id", existing_type=sa.Integer(), nullable=True
                )
                batch.create_check_constraint(
                    "ck_recurring_payee",
                    "to_account_id IS NOT NULL OR payee_id IS NOT NULL",
                )
            op.execute(
                "UPDATE recurring_items SET payee_id=NULL WHERE to_account_id IS NOT NULL"
            )
            if op.get_bind().exec_driver_sql("PRAGMA foreign_key_check").fetchall():
                raise RuntimeError("transfer migration foreign key validation failed")
            for sql in reporting.create_views_sql():
                op.execute(sql)
    finally:
        with op.get_context().autocommit_block():
            op.execute("PRAGMA foreign_keys=ON")


def downgrade() -> None:
    raise NotImplementedError("Restore a backup to restore transfer payees")
