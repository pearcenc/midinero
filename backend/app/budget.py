"""Pure current-plan Budget derivation; every amount has one allocation (#0366)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from app.cadence import add_months
from app.forecast import Series, project_transactions
from app.money import from_minor_units, to_minor_units

Direction = Literal["outflow", "inflow"]
ExceptionReason = Literal["one_time", "finite_series", "overdue_pending"]


@dataclass(frozen=True)
class PlanItem:
    series: Series
    label_id: int | None


@dataclass(frozen=True)
class Actual:
    date: date
    amount: Decimal
    kind: str
    label_id: int | None


@dataclass(frozen=True)
class Row:
    direction: Direction
    label_id: int | None
    reference_amount: Decimal
    planned: Decimal
    actual: Decimal
    actual_count: int

    @property
    def variance(self) -> Decimal:
        return self.actual - self.planned


@dataclass(frozen=True)
class Totals:
    planned: Decimal
    actual: Decimal

    @property
    def variance(self) -> Decimal:
        return self.actual - self.planned


def totals(rows: list[Row], direction: Direction) -> Totals:
    selected = [row for row in rows if row.direction == direction]
    return Totals(
        sum((row.planned for row in selected), Decimal(0)),
        sum((row.actual for row in selected), Decimal(0)),
    )


@dataclass(frozen=True)
class PlanException:
    item_id: int
    payee: str
    direction: Direction
    label_id: int | None
    reasons: tuple[ExceptionReason, ...]
    due_date: date | None
    remaining_count: int | None
    reference_occurrences: int
    reference_amount: Decimal
    one_time_amount: Decimal | None = None


def reference_window(as_of: date) -> tuple[date, date]:
    """Twelve calendar months, inclusive, ending before the clamped anniversary."""
    return as_of, add_months(as_of, 12) - timedelta(days=1)


def _label_order(label: int | None) -> int:
    return label if label is not None else -1


def _scaled_cents(
    reference: dict[int | None, int], days: int, reference_days: int
) -> dict[int | None, int]:
    """Round the household amount once, then allocate cents by largest remainder."""
    scaled = {key: value * days // reference_days for key, value in reference.items()}
    total = sum(reference.values()) * days
    rounded_total = (total * 2 + reference_days) // (reference_days * 2)
    remainder_order = sorted(
        reference,
        key=lambda key: (
            -(reference[key] * days % reference_days),
            _label_order(key),
        ),
    )
    for key in remainder_order[: rounded_total - sum(scaled.values())]:
        scaled[key] += 1
    return scaled


def derive_budget(
    as_of: date, start: date, end: date, plan: list[PlanItem], actuals: list[Actual]
) -> tuple[list[Row], list[PlanException]]:
    """Scale today's plan by inclusive days; group gross actual flows once.

    One-time occurrences remain dated exceptions and never enter the rate.
    Positive refunds are inflows, since the ledger has no refund linkage. Card
    payoff projections and future register entries are not recurring plan inputs.
    """
    if end < start:
        raise ValueError("end must not be before start")
    reference_start, reference_end = reference_window(as_of)
    days = (end - start).days + 1
    reference_days = (reference_end - reference_start).days + 1
    reference: dict[Direction, dict[int | None, int]] = {
        "outflow": {None: 0},
        "inflow": {None: 0},
    }
    actual: dict[tuple[Direction, int | None], int] = defaultdict(int)
    counts: dict[tuple[Direction, int | None], int] = defaultdict(int)
    exceptions: list[PlanException] = []
    for item in plan:
        series = item.series
        if series.kind not in {"bill", "deposit"}:
            raise ValueError("Budget plan must contain only bills and deposits")
        direction: Direction = "outflow" if series.kind == "bill" else "inflow"
        # Budget rates count scheduled dates, without forecast catch-up (#0385).
        projected = project_transactions(
            series, reference_start, reference_end, today=date.min
        )
        cents = sum(abs(to_minor_units(row.amount, 2)) for row in projected)
        group = reference[direction]
        group.setdefault(item.label_id, 0)
        if series.frequency != "once":
            group[item.label_id] += cents
        reasons: list[ExceptionReason] = []
        if series.frequency == "once":
            reasons.append("one_time")
        if series.remaining_count is not None:
            reasons.append("finite_series")
        if series.seed_date is not None and series.seed_date < as_of:
            reasons.append("overdue_pending")
        if reasons:
            exceptions.append(
                PlanException(
                    series.item_id,
                    series.payee,
                    direction,
                    item.label_id,
                    tuple(reasons),
                    series.seed_date,
                    series.remaining_count,
                    len(projected),
                    from_minor_units(cents, 2),
                    from_minor_units(cents, 2)
                    if series.frequency == "once" and projected
                    else None,
                )
            )
    for entry in actuals:
        if (
            entry.kind == "transfer"
            or entry.amount == 0
            or not start <= entry.date <= end
        ):
            continue
        direction = "outflow" if entry.amount < 0 else "inflow"
        key = (direction, entry.label_id)
        actual[key] += abs(to_minor_units(entry.amount, 2))
        counts[key] += 1
        reference[direction].setdefault(entry.label_id, 0)
    rows: list[Row] = []
    for direction in ("outflow", "inflow"):
        scaled = _scaled_cents(reference[direction], days, reference_days)
        for label in sorted(scaled, key=_label_order):
            key = (direction, label)
            rows.append(
                Row(
                    direction,
                    label,
                    from_minor_units(reference[direction][label], 2),
                    from_minor_units(scaled[label], 2),
                    from_minor_units(actual[key], 2),
                    counts[key],
                )
            )
    return rows, exceptions
