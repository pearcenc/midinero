"""Drop the Amazon import and the purchase classifier that served it.

The six ``amazon_*`` tables and the four ``purchase_classification_*`` tables
go, with their rows, and so do the saved layouts of the Amazon grids. Labels
the import already applied stay on their ledger entries. Downgrade is refused,
because the dropped rows cannot be reconstructed.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0031_remove_amazon_import"
down_revision: str | None = "0030_one_proposal_per_occurrence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Referencing tables first: foreign keys are enforced while a table is dropped.
_TABLES = (
    "purchase_classification_entries",
    "purchase_classification_chunks",
    "purchase_classification_runs",
    "purchase_classification_promotions",
    "amazon_ledger_labels",
    "amazon_staged_shipments",
    "amazon_staged_refunds",
    "amazon_staged_payments",
    "amazon_staged_orders",
    "amazon_import_sessions",
)


def upgrade() -> None:
    for table in _TABLES:
        op.drop_table(table)
    op.execute("DELETE FROM grid_layouts WHERE grid_id LIKE 'amazon-%'")


def downgrade() -> None:
    raise NotImplementedError(
        "The Amazon import's tables are gone for good; restore a backup"
    )
