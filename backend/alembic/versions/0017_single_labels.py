"""Collapse ordinary tags and Budget categories into single labels (#0375)."""

from collections.abc import Sequence

from alembic import op
from app import reporting, reporting_legacy

revision: str = "0017_single_labels"
down_revision: str | None = "0016_workflow_help"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # SQLite DDL needs an explicit savepoint to roll back with the data (#0375).
    with op.get_bind().begin_nested():
        _convert()


def _convert() -> None:
    for statement in (*reporting_legacy.drop_views_sql(), *reporting.drop_views_sql()):
        op.execute(statement)
    op.execute("ALTER TABLE tags RENAME TO labels")
    op.execute("DROP INDEX ix_tags_name")
    op.execute("CREATE INDEX ix_labels_name ON labels (name)")
    for entity, associations, owner in (
        ("ledger_entries", "ledger_entry_tags", "ledger_entry_id"),
        ("recurring_items", "recurring_item_tags", "item_id"),
    ):
        op.execute(f"ALTER TABLE {entity} RENAME COLUMN budget_category_id TO label_id")
        op.execute(
            f"UPDATE {entity} SET label_id = COALESCE(label_id, "
            f"(SELECT min(tag_id) FROM {associations} WHERE {owner} = {entity}.id))"
        )
        op.execute(f"DROP TABLE {associations}")
    op.execute("ALTER TABLE amazon_ledger_tags RENAME TO amazon_ledger_labels")
    op.execute("ALTER TABLE amazon_ledger_labels RENAME COLUMN tag_id TO label_id")
    for prefix in ("proposal", "final"):
        op.execute(
            f"ALTER TABLE purchase_classification_entries RENAME COLUMN "
            f"{prefix}_tag_id TO {prefix}_label_id"
        )
    for statement in reporting_legacy.create_label_views_sql():
        op.execute(statement)


def downgrade() -> None:
    raise NotImplementedError("Single-label collapse is irreversible; restore a backup")
