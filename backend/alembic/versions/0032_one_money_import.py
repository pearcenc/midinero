"""One Money import per database, including detection of earlier imports (#0460)."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0032_one_money_import"
down_revision: str | None = "0031_remove_amazon_import"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "money_import_record",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("filename", sa.Text(), nullable=True),
        sa.Column(
            "imported_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("summary", sa.JSON(), nullable=True),
        sa.CheckConstraint("id = 1", name="ck_money_import_singleton"),
    )
    op.execute("""
        INSERT INTO money_import_record (id, filename, imported_at, summary)
        SELECT 1, NULL, MIN(created_at), NULL FROM ledger_entries
        WHERE substr(fitid, 1, 4) = 'mny:' HAVING count(*) > 0
    """)


def downgrade() -> None:
    raise NotImplementedError(
        "The one-import record cannot be discarded; restore a backup"
    )
