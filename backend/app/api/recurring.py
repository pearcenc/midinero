"""Recurring series API — the Bills grid data source and CRUD.

One row per series, with the series' current (earliest pending) occurrence
folded in. The grid's sorting, overdue, and liveness are derived in the
service from the pure cadence/recurring modules.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

import app.repositories as repo
import app.services as services
from app import clock
from app.authz import read_safe
from app.cadence import FREQUENCIES, end_step
from app.db import get_session
from app.models import RecurringItem
from app.schemas import (
    FrequencyOption,
    OccurrenceAmountsRequest,
    OverrideImpactOut,
    RecurringCreateRequest,
    RecurringEnterRequest,
    RecurringGridRow,
    RecurringOccurrencesOut,
    RecurringSkipRequest,
    RecurringUpdateRequest,
)

router = APIRouter(prefix="/api/recurring", tags=["recurring"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def _load_row(session: AsyncSession, item: RecurringItem) -> RecurringGridRow:
    """Assemble one grid row, resolving payee/account names, label, occurrence."""
    payee = await repo.get_payee(session, item.payee_id)
    account = await repo.get_account(session, item.account_id)
    occurrence = await repo.get_pending_occurrence(session, item.id)
    label = (
        await repo.get_label(session, item.label_id)
        if item.label_id is not None
        else None
    )
    last_posted = await repo.get_last_posted(session, item.id)
    overrides = await repo.override_amounts(session, [item.id])
    return services.compose_series(
        item,
        payee.name if payee is not None else "Transfer",
        account.name if account is not None else None,
        occurrence,
        clock.today(),
        label,
        last_posted=last_posted,
        overrides=overrides.get(item.id),
    )


@router.get("", response_model=list[RecurringGridRow])
@read_safe
async def list_recurring(session: SessionDep) -> list[RecurringGridRow]:
    items = await repo.list_recurring(session)
    return [await _load_row(session, item) for item in items]


@router.get("/frequencies", response_model=list[FrequencyOption])
@read_safe
async def list_frequencies() -> list[FrequencyOption]:
    """The twelve selectable frequencies, with the end-date step projection."""
    return [
        FrequencyOption(
            key=f.key,
            label=f.label,
            months=m,
            days=d,
        )
        for f in FREQUENCIES.values()
        for m, d in (end_step(f.key),)
    ]


@router.get("/{item_id}", response_model=RecurringGridRow)
@read_safe
async def get_recurring(item_id: int, session: SessionDep) -> RecurringGridRow:
    item = await repo.get_recurring(session, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="recurring item not found")
    return await _load_row(session, item)


@router.post("", response_model=RecurringGridRow, status_code=status.HTTP_201_CREATED)
async def create_recurring(
    body: RecurringCreateRequest, session: SessionDep
) -> RecurringGridRow:
    try:
        item = await services.create_recurring(
            session,
            kind=body.kind.value,
            payee_id=body.payee_id,
            account_id=body.account_id,
            amount=body.amount,
            frequency=body.frequency,
            next_date=body.next_date,
            remaining_count=body.remaining_count,
            memo=body.memo,
            label_id=body.label_id,
            budget_only=body.budget_only,
            to_account_id=body.to_account_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await _load_row(session, item)


@router.patch("/{item_id}", response_model=RecurringGridRow)
async def update_recurring(
    item_id: int, body: RecurringUpdateRequest, session: SessionDep
) -> RecurringGridRow:
    item = await repo.get_recurring(session, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="recurring item not found")
    edits = body.model_dump(exclude_unset=True)
    try:
        item = await services.update_recurring(session, item, edits)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await _load_row(session, item)


@router.post("/{item_id}/skip", response_model=RecurringGridRow)
async def skip_recurring(
    item_id: int, body: RecurringSkipRequest, session: SessionDep
) -> RecurringGridRow:
    """Skip unrecorded occurrence(s) and advance the series' pointer."""
    item = await repo.get_recurring(session, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="recurring item not found")
    await services.skip_recurring(session, item, body.mode, clock.today())
    return await _load_row(session, item)


@router.post("/{item_id}/enter", response_model=RecurringGridRow)
async def enter_recurring(
    item_id: int, body: RecurringEnterRequest, session: SessionDep
) -> RecurringGridRow:
    """Turn the current occurrence into a manual ledger entry and advance.

    Creates a ``manual`` ledger row from the entered values (signed by kind),
    marks the current occurrence ``entered``, records an accepted link, labels
    the row, and advances the series' pointer. Overrides are scoped to this
    occurrence only.
    """
    item = await repo.get_recurring(session, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="recurring item not found")
    try:
        await services.enter_recurring(
            session,
            item,
            account_id=body.account_id,
            entry_date=body.date,
            amount=body.amount,
            payee_id=body.payee_id,
            memo=body.memo,
            check_num=body.check_num,
            label_id=(
                body.label_id if "label_id" in body.model_fields_set else "series"
            ),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await _load_row(session, item)


async def _require_item(session: AsyncSession, item_id: int) -> RecurringItem:
    item = await repo.get_recurring(session, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="recurring item not found")
    return item


@router.get("/{item_id}/occurrences", response_model=RecurringOccurrencesOut)
@read_safe
async def list_occurrences(
    item_id: int,
    session: SessionDep,
    count: Annotated[int, Query(ge=1, le=services.OCCURRENCE_HORIZON)] = (
        services.OCCURRENCE_HORIZON
    ),
) -> RecurringOccurrencesOut:
    """The series' next occurrences with their effective amounts (#0319)."""
    item = await _require_item(session, item_id)
    return await services.list_upcoming_occurrences(session, item, count)


@router.put("/{item_id}/occurrences", response_model=RecurringOccurrencesOut)
async def set_occurrence_amounts(
    item_id: int, body: OccurrenceAmountsRequest, session: SessionDep
) -> RecurringOccurrencesOut:
    """Set or clear a batch of occurrence amounts in one transaction."""
    item = await _require_item(session, item_id)
    try:
        await services.set_occurrence_amounts(
            session, item, [(edit.due_date, edit.amount) for edit in body.overrides]
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await services.list_upcoming_occurrences(session, item)


@router.get("/{item_id}/override-impact", response_model=OverrideImpactOut)
@read_safe
async def override_impact(
    item_id: int,
    session: SessionDep,
    next_date: date,
    frequency: str,
    remaining_count: Annotated[int | None, Query(ge=1)] = None,
) -> OverrideImpactOut:
    """How many overrides a proposed next date / frequency / count would drop.

    ``remaining_count`` absent means the proposed series has no end.
    """
    item = await _require_item(session, item_id)
    try:
        dates = await services.override_impact(
            session,
            item,
            next_date=next_date,
            frequency=frequency,
            remaining_count=remaining_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return OverrideImpactOut(discarded_count=len(dates), discarded_dates=dates)


@router.delete("/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_recurring(item_id: int, session: SessionDep) -> Response:
    item = await repo.get_recurring(session, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="recurring item not found")
    await services.delete_recurring(session, item)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
