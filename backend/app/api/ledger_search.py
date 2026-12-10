"""Ledger search API — cross-account, server-side search with filters.

The register endpoint (``/api/accounts/{id}/ledger``) only keyset-pages time.
This endpoint lets a user find transactions at scale: free-text ``q`` against
``payee``/``memo`` plus optional filters (``account_id``, ``date_from``/
``date_to``, ``amount_min``/``amount_max``, ``kind``, ``label``). Results omit the
running-balance column (matches are not contiguous in the ledger) and instead
report ``total_matches``/``total_sum``; keyset pagination mirrors the register.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

import app.repositories as repo
import app.services as services
from app.authz import read_safe
from app.db import get_session
from app.ledger import (
    STATUS_IMPORTED_EDITED,
    STATUS_MONEY_IMPORTED_EDITED,
    entry_status,
    match_state,
)
from app.models import EntryKind, Label, LedgerEntry, LedgerImportOverride
from app.schemas import (
    LedgerSearchBulkLabelOut,
    LedgerSearchBulkLabelRequest,
    LedgerSearchEntryOut,
    LedgerSearchLabelSelectionOut,
    LedgerSearchOut,
    LedgerSearchSelection,
    decode_cursor,
    encode_cursor,
)

router = APIRouter(prefix="/api/ledger", tags=["ledger-search"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
_DEFAULT_LIMIT = 50
_MAX_LIMIT = 200

# Statuses whose edited-imported rows attach ``original_*`` originals (same set
# as the register API).
_EDITED_STATUSES = {STATUS_IMPORTED_EDITED, STATUS_MONEY_IMPORTED_EDITED}


def _parse_amount(value: str, name: str) -> Decimal:
    try:
        return Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"invalid {name} amount: {value!r}",
        ) from exc


def _build_search_out(
    entry: LedgerEntry,
    account_name: str | None,
    overrides: dict[int, LedgerImportOverride],
    labels_by_entry: dict[int, Label],
    agreed_ids: set[int],
) -> LedgerSearchEntryOut:
    """Assemble one result row from pre-fetched batch maps (feature #0069).

    All the per-row data (override snapshot, label, accepted-match state) is
    resolved by the caller in a handful of set-based queries, so building a page
    never issues an N+1 query per row — the dominant cost on a large/remote DB.
    """
    source = entry.source.value
    override = overrides.get(entry.id)
    status_value = entry_status(source, override is not None)
    agreed = entry.id in agreed_ids
    out = LedgerSearchEntryOut(
        id=entry.id,
        account_id=entry.account_id,
        account_name=account_name,
        date=entry.date,
        amount=str(entry.amount),
        kind=entry.kind.value,
        payee=entry.payee,
        memo=entry.memo,
        check_num=entry.check_num,
        source=source,
        status=status_value,
        match_state=match_state(source, agreed),
        label=services.label_out(labels_by_entry.get(entry.id)),
    )
    if status_value in _EDITED_STATUSES and override is not None:
        out.original_amount = str(override.original_amount)
        out.original_date = override.original_date
        out.original_payee = override.original_payee
        out.original_memo = override.original_memo
        out.original_check_num = override.original_check_num
        out.original_fitid = override.original_fitid
    return out


@router.get("/search", response_model=LedgerSearchOut)
@read_safe
async def search_ledger(
    session: SessionDep,
    q: Annotated[str | None, Query()] = None,
    account_id: Annotated[int | None, Query()] = None,
    date_from: Annotated[date | None, Query()] = None,
    date_to: Annotated[date | None, Query()] = None,
    amount_min: Annotated[str | None, Query()] = None,
    amount_max: Annotated[str | None, Query()] = None,
    kind: Annotated[EntryKind | None, Query()] = None,
    label: Annotated[str | None, Query()] = None,
    label_scope: int | Literal["unlabelled"] | None = None,
    budget_direction: Literal["outflow", "inflow"] | None = None,
    before: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=_MAX_LIMIT)] = _DEFAULT_LIMIT,
) -> LedgerSearchOut:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="date_from must not be after date_to",
        )

    account_ids: list[int] | None = None
    if account_id is not None:
        if await repo.get_account(session, account_id) is None:
            raise HTTPException(status_code=404, detail="account not found")
        account_ids = [account_id]

    amt_min = (
        _parse_amount(amount_min, "amount_min") if amount_min is not None else None
    )
    amt_max = (
        _parse_amount(amount_max, "amount_max") if amount_max is not None else None
    )

    before_cursor = decode_cursor(before)
    result = await repo.search_ledger(
        session,
        q=q or None,
        account_ids=account_ids,
        date_from=date_from,
        date_to=date_to,
        amount_min=amt_min,
        amount_max=amt_max,
        kind=kind,
        label=label or None,
        label_scope=label_scope,
        budget_direction=budget_direction,
        limit=limit,
        before=before_cursor,
    )

    # Preload account names once so cross-account rows are annotated without an
    # N+1 lookup per match (single-user app, so listing all accounts is cheap).
    accounts = {a.id: a.name for a in await repo.list_accounts(session)}

    # Batch the per-row enrichment (override snapshot, label, accepted-match
    # state) into a handful of set-based queries instead of ~3 queries per row —
    # this is what dominates latency on a large/remote ledger.
    entry_ids = [e.id for e in result.entries]
    if entry_ids:
        overrides = await repo.get_overrides(session, entry_ids)
        labels_by_entry = await repo.list_entry_labels_many(session, entry_ids)
        agreed_ids = await repo.accepted_link_entry_ids(session, entry_ids)
    else:
        overrides, labels_by_entry, agreed_ids = {}, {}, set()

    entries: list[LedgerSearchEntryOut] = [
        _build_search_out(
            entry,
            accounts.get(entry.account_id),
            overrides,
            labels_by_entry,
            agreed_ids,
        )
        for entry in result.entries
    ]

    prev_cursor = None
    if result.has_older and result.entries:
        first = result.entries[0]
        prev_cursor = encode_cursor(first.date, first.id)
    next_cursor = None
    if result.has_newer and result.entries:
        last = result.entries[-1]
        next_cursor = encode_cursor(last.date, last.id)

    return LedgerSearchOut(
        entries=entries,
        total_matches=result.total_matches,
        total_sum=str(result.total_sum),
        prev_cursor=prev_cursor,
        next_cursor=next_cursor,
    )


@router.post("/search/bulk-label", response_model=LedgerSearchBulkLabelOut)
async def bulk_set_search_label(
    body: LedgerSearchBulkLabelRequest, session: SessionDep
) -> LedgerSearchBulkLabelOut:
    """Replace or clear the one label across the complete selected scope."""
    if (
        body.label_id is not None
        and await repo.get_label(session, body.label_id) is None
    ):
        raise HTTPException(status_code=404, detail="label not found")
    entry_ids = await _selection_entry_ids(body, session)
    await repo.set_entries_label(session, entry_ids, body.label_id)
    await session.commit()
    return LedgerSearchBulkLabelOut(updated_count=len(entry_ids))


async def _selection_entry_ids(
    body: LedgerSearchSelection, session: AsyncSession
) -> list[int]:
    """Resolve and validate the complete set represented by a search selection."""
    if body.select_all == (body.entry_ids is not None):
        raise HTTPException(
            status_code=422,
            detail="choose exactly one of select_all or entry_ids",
        )
    if body.select_all:
        if (
            body.date_from is not None
            and body.date_to is not None
            and body.date_from > body.date_to
        ):
            raise HTTPException(
                status_code=400, detail="date_from must not be after date_to"
            )
        account_ids = [body.account_id] if body.account_id is not None else None
        if (
            body.account_id is not None
            and await repo.get_account(session, body.account_id) is None
        ):
            raise HTTPException(status_code=404, detail="account not found")
        entry_ids = await repo.search_ledger_ids(
            session,
            q=body.q or None,
            account_ids=account_ids,
            date_from=body.date_from,
            date_to=body.date_to,
            amount_min=(
                _parse_amount(body.amount_min, "amount_min")
                if body.amount_min
                else None
            ),
            amount_max=(
                _parse_amount(body.amount_max, "amount_max")
                if body.amount_max
                else None
            ),
            kind=body.kind,
            label=body.label or None,
            label_scope=body.label_scope,
            budget_direction=body.budget_direction,
        )
        excluded = set(body.excluded_entry_ids)
        entry_ids = [entry_id for entry_id in entry_ids if entry_id not in excluded]
    else:
        entry_ids = list(dict.fromkeys(body.entry_ids or []))
    if not entry_ids:
        raise HTTPException(
            status_code=422, detail="at least one ledger entry is required"
        )
    if len(await repo.get_ledger_entries(session, entry_ids)) != len(entry_ids):
        raise HTTPException(status_code=404, detail="ledger entry not found")
    return entry_ids


# Read-safe by declaration (#0185): despite the POST, this only resolves a
# selection to entry ids and their current labels. Nothing is written.
@router.post("/search/label-selection", response_model=LedgerSearchLabelSelectionOut)
@read_safe
async def search_label_selection(
    body: LedgerSearchSelection, session: SessionDep
) -> LedgerSearchLabelSelectionOut:
    """Describe the label across all selected matches, including unloaded pages."""
    entry_ids = await _selection_entry_ids(body, session)
    entries = await repo.get_ledger_entries(session, entry_ids)
    labels = {entry.label_id for entry in entries.values()}
    if len(labels) == 1:
        return LedgerSearchLabelSelectionOut(uniform=True, label_id=labels.pop())
    return LedgerSearchLabelSelectionOut(uniform=False)
