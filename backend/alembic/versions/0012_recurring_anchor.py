"""Preserve calendar anchor days and repair evidenced drift (#0362)."""

from __future__ import annotations

import calendar
from collections.abc import Sequence
from datetime import date

import sqlalchemy as sa

from alembic import op

revision: str = "0012_recurring_anchor"
down_revision: str | None = "0011_custom_model_sources"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MONTHS = {
    "monthly": 1,
    "quarterly": 3,
    "every4months": 4,
    "every6months": 6,
    "yearly": 12,
}


def _step(due: date, months: int, day: int) -> date:
    index = due.year * 12 + due.month - 1 + months
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def upgrade() -> None:
    op.add_column(
        "recurring_items", sa.Column("anchor_day", sa.Integer(), nullable=True)
    )
    conn = op.get_bind()
    items = (
        conn.execute(sa.text("SELECT id, frequency, next_date FROM recurring_items"))
        .mappings()
        .all()
    )
    for item in items:
        pointer = date.fromisoformat(item["next_date"])
        anchor = pointer.day
        months = _MONTHS.get(item["frequency"])
        rows = (
            conn.execute(
                sa.text(
                    "SELECT id, seq, due_date, status FROM recurring_occurrences "
                    "WHERE item_id = :id ORDER BY seq"
                ),
                {"id": item["id"]},
            )
            .mappings()
            .all()
        )
        dates = [date.fromisoformat(row["due_date"]) for row in rows]
        # Repair only an uninterrupted, unedited old-cadence chain ending in
        # its sole pending pointer. Otherwise preserve the explicit current date.
        reliable = bool(
            months
            and rows
            and rows[0]["seq"] == 0
            and rows[-1]["status"] == "pending"
            and dates[-1] == pointer
            and all(row["status"] != "pending" for row in rows[:-1])
            and all(
                b["seq"] == a["seq"] + 1 for a, b in zip(rows, rows[1:], strict=False)
            )
        )
        if reliable and months is not None:
            reliable = all(
                _step(a, months, a.day) == b
                for a, b in zip(dates, dates[1:], strict=False)
            )
        if reliable and months is not None:
            anchor = dates[0].day
            corrected = _step(pointer, 0, anchor)
            overrides = (
                conn.execute(
                    sa.text(
                        "SELECT due_date, amount FROM recurring_occurrence_overrides WHERE item_id = :id"
                    ),
                    {"id": item["id"]},
                )
                .mappings()
                .all()
            )
            # Remap only overrides on the old projected chain, preserving their
            # occurrence index and amount. Historical dates and amounts stay put.
            mapping: dict[str, str] = {}
            if overrides:
                last = max(date.fromisoformat(o["due_date"]) for o in overrides)
                old, new = pointer, corrected
                while old <= last:
                    mapping[old.isoformat()] = new.isoformat()
                    old, new = _step(old, months, old.day), _step(new, months, anchor)
                shifted = [
                    (mapping.get(o["due_date"], o["due_date"]), o["amount"])
                    for o in overrides
                ]
                # Unexpected stranded overrides can collide with repaired dates;
                # keep the whole schedule unchanged rather than choose an amount.
                if len({d for d, _ in shifted}) != len(shifted):
                    anchor, corrected = pointer.day, pointer
                else:
                    for override, (due, _) in zip(overrides, shifted, strict=True):
                        conn.execute(
                            sa.text(
                                "UPDATE recurring_occurrence_overrides SET due_date = :due "
                                "WHERE item_id = :id AND due_date = :old_due"
                            ),
                            {
                                "id": item["id"],
                                "due": due,
                                "old_due": override["due_date"],
                            },
                        )
            conn.execute(
                sa.text(
                    "UPDATE recurring_occurrences SET due_date = :due WHERE id = :id"
                ),
                {"due": corrected.isoformat(), "id": rows[-1]["id"]},
            )
            conn.execute(
                sa.text("UPDATE recurring_items SET next_date = :due WHERE id = :id"),
                {"due": corrected.isoformat(), "id": item["id"]},
            )
        conn.execute(
            sa.text("UPDATE recurring_items SET anchor_day = :day WHERE id = :id"),
            {"day": anchor, "id": item["id"]},
        )


def downgrade() -> None:
    op.drop_column("recurring_items", "anchor_day")
