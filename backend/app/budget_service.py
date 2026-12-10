"""Gather Budget facts once for the API and read-only agent tool (#0366)."""

from datetime import date
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app import budget, clock
from app import repositories as repo
from app.forecast import Series
from app.recurring import pending_after_elapsed
from app.schemas import (
    BudgetExceptionOut,
    BudgetOneTimeOut,
    BudgetResponse,
    BudgetRowOut,
    BudgetTotals,
)


async def build_budget(
    session: AsyncSession,
    start: date | None = None,
    end: date | None = None,
    *,
    label: int | Literal["unlabelled"] | None = None,
) -> BudgetResponse:
    """Today's plan scaled to a requested inclusive span, never a plan snapshot."""
    as_of = clock.today()
    end = end if end is not None else as_of
    if start is None:
        oldest, _ = await repo.ledger_date_coverage(session)
        start = min(oldest, end) if oldest is not None else end
    if end < start:
        raise ValueError("end must not be before start")
    reference_start, reference_end = budget.reference_window(as_of)
    items = await repo.list_recurring(session)
    overrides = await repo.override_amounts(session, [item.id for item in items])
    plan = []
    for item in items:
        if item.to_account_id is not None:
            continue
        pending = await repo.get_pending_occurrence(session, item.id)
        payee = await repo.get_payee(session, item.payee_id)
        effective_seed = pending.due_date if pending is not None else None
        remaining = item.remaining_count
        if item.budget_only:
            effective_seed, remaining = pending_after_elapsed(
                effective_seed, item.frequency, remaining, as_of, item.anchor_day
            )
        plan.append(
            budget.PlanItem(
                Series(
                    item_id=item.id,
                    kind=item.kind.value,
                    amount=item.amount,
                    frequency=item.frequency,
                    payee=payee.name if payee is not None else "(unknown)",
                    account_id=item.account_id,
                    account_name="",
                    seed_date=effective_seed,
                    remaining_count=remaining,
                    anchor_day=item.anchor_day,
                    overrides=overrides.get(item.id, {}),
                ),
                item.label_id,
            )
        )
    entries = await repo.list_budget_entries(session, start=start, end=end)
    rows, exceptions = budget.derive_budget(
        as_of,
        start,
        end,
        plan,
        [
            budget.Actual(entry.date, entry.amount, entry.kind.value, entry.label_id)
            for entry in entries
        ],
    )
    if label is not None:
        label_id = None if label == "unlabelled" else label
        rows = [row for row in rows if row.label_id == label_id]
        exceptions = [item for item in exceptions if item.label_id == label_id]
    labels = {label.id: label for label in await repo.list_labels(session)}
    output_rows = [
        BudgetRowOut(
            direction=row.direction,
            label_id=row.label_id,
            label_name=labels[row.label_id].name
            if row.label_id is not None
            else "Unlabelled",
            color=labels[row.label_id].color if row.label_id is not None else None,
            reference_amount=f"{row.reference_amount:.2f}",
            planned=f"{row.planned:.2f}",
            actual=f"{row.actual:.2f}",
            variance=f"{row.variance:.2f}",
            actual_count=row.actual_count,
        )
        for row in rows
    ]

    def totals(direction: budget.Direction) -> BudgetTotals:
        result = budget.totals(rows, direction)
        return BudgetTotals(
            planned=f"{result.planned:.2f}",
            actual=f"{result.actual:.2f}",
            variance=f"{result.variance:.2f}",
        )

    return BudgetResponse(
        label_filter=label,
        as_of=as_of,
        start=start,
        end=end,
        reference_start=reference_start,
        reference_end=reference_end,
        rows=output_rows,
        one_time=[
            BudgetOneTimeOut(
                item_id=item.item_id,
                label_id=item.label_id,
                payee=item.payee,
                direction=item.direction,
                due_date=item.due_date,
                amount=f"{item.one_time_amount:.2f}",
            )
            for item in sorted(
                exceptions, key=lambda item: (item.due_date or as_of, item.item_id)
            )
            if item.one_time_amount is not None and item.due_date is not None
        ],
        outflows=totals("outflow"),
        inflows=totals("inflow"),
        exceptions=[
            BudgetExceptionOut(
                item_id=item.item_id,
                payee=item.payee,
                direction=item.direction,
                label_id=item.label_id,
                reasons=list(item.reasons),
                due_date=item.due_date,
                remaining_count=remaining,
                reference_occurrences=item.reference_occurrences,
                reference_amount=f"{item.reference_amount:.2f}",
            )
            for item in exceptions
        ],
    )
