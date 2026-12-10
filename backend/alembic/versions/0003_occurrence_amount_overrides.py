"""Per-occurrence amount overrides (story #0318, feature #0317).

Adds ``recurring_occurrence_overrides`` — a future occurrence's own amount, keyed
``(item_id, due_date)`` — and makes the pending occurrence carry no copied
amount: ``recurring_occurrences.scheduled_amount`` becomes nullable, and a
``CHECK`` holds it null exactly while the occurrence is pending.

A pending amount that differs from its series is the one fact here that would
otherwise be lost (a Money import stores one per instance), so it is carried into
the override store before the column is nulled. Every other pending amount was a
copy of the series amount and is simply dropped.

Two SQLite details shape the order of operations:

* A table rebuild ends in ``ALTER TABLE … RENAME``, which re-parses every view
  and fails on one that names a table not yet created. The curated views are
  dropped first and recreated last, from ``app/reporting.py`` as ``0002`` does.
* Dropping ``recurring_occurrences`` during the rebuild trips the foreign key
  from ``ledger_occurrence_links``, and neither escape SQLite offers works
  here: ``foreign_keys = OFF`` is a no-op inside the migration's transaction,
  and a deferred violation is never repaid by the renamed table. So
  :func:`_links_stashed` moves the link rows aside for the rebuild and puts them
  back, ids and all; nothing references the links themselves.

Revision ID: 0003_occurrence_amount_overrides
Revises: 0002_agent_reporting_views
Create Date: 2026-10-07
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager

import sqlalchemy as sa

import app.columns
from alembic import op
from app.reporting_legacy import create_views_sql, drop_views_sql

revision: str = "0003_occurrence_amount_overrides"
down_revision: str | None = "0002_agent_reporting_views"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHECK = "ck_occurrence_amount_recorded_when_resolved"


@contextmanager
def _links_stashed() -> Iterator[None]:
    """Hold ``ledger_occurrence_links`` in a temp table while the block runs."""
    op.execute("CREATE TEMP TABLE _links_0003 AS SELECT * FROM ledger_occurrence_links")
    op.execute("DELETE FROM ledger_occurrence_links")
    yield
    op.execute("INSERT INTO ledger_occurrence_links SELECT * FROM _links_0003")
    op.execute("DROP TABLE _links_0003")


def upgrade() -> None:
    for statement in drop_views_sql():
        op.execute(statement)

    op.create_table(
        "recurring_occurrence_overrides",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("item_id", sa.Integer(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("amount", app.columns.Money(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.CheckConstraint("amount > 0", name="ck_occurrence_override_positive"),
        sa.ForeignKeyConstraint(
            ["item_id"], ["recurring_items.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("item_id", "due_date", name="uq_occurrence_override_date"),
    )

    # Carry a differing pending amount into the store; the lowest seq wins if a
    # series somehow has two pending rows on one date. Money is minor units, so
    # the comparison is exact.
    op.execute(
        """
        INSERT OR IGNORE INTO recurring_occurrence_overrides
            (item_id, due_date, amount)
        SELECT o.item_id, o.due_date, o.scheduled_amount
        FROM recurring_occurrences o
        JOIN recurring_items r ON r.id = o.item_id
        WHERE o.status = 'pending'
          AND o.scheduled_amount > 0
          AND o.scheduled_amount <> r.amount
        ORDER BY o.item_id, o.seq
        """
    )

    with _links_stashed():
        with op.batch_alter_table("recurring_occurrences") as batch_op:
            batch_op.alter_column(
                "scheduled_amount", existing_type=app.columns.Money(), nullable=True
            )
        op.execute(
            "UPDATE recurring_occurrences SET scheduled_amount = NULL "
            "WHERE status = 'pending'"
        )
        with op.batch_alter_table("recurring_occurrences") as batch_op:
            batch_op.create_check_constraint(
                _CHECK, "(status = 'pending') = (scheduled_amount IS NULL)"
            )

    for statement in create_views_sql(include_budget_categories=False):
        op.execute(statement)


def downgrade() -> None:
    for statement in drop_views_sql():
        op.execute(statement)

    with _links_stashed():
        with op.batch_alter_table("recurring_occurrences") as batch_op:
            batch_op.drop_constraint(_CHECK, type_="check")
        op.execute(
            """
            UPDATE recurring_occurrences
            SET scheduled_amount = COALESCE(
                (SELECT ov.amount FROM recurring_occurrence_overrides ov
                 WHERE ov.item_id = recurring_occurrences.item_id
                   AND ov.due_date = recurring_occurrences.due_date),
                (SELECT r.amount FROM recurring_items r
                 WHERE r.id = recurring_occurrences.item_id))
            WHERE scheduled_amount IS NULL
            """
        )
        with op.batch_alter_table("recurring_occurrences") as batch_op:
            batch_op.alter_column(
                "scheduled_amount", existing_type=app.columns.Money(), nullable=False
            )
    op.drop_table("recurring_occurrence_overrides")

    for statement in create_views_sql(include_budget_categories=False):
        op.execute(statement)
