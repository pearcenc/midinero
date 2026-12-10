"""Ledger API — keyset pages with running balances, plus create/edit/delete.

Running balances are assembled from the repository's ``balance_before`` (the
sum strictly before the page, anchored on the account's opening balance) plus
:func:`app.ledger.attach_balances`, per AC.5 (running balance = opening balance
plus the cumulative change across the loaded entries).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

import app.repositories as repo
import app.services as services
from app.authz import read_safe
from app.balance import running_balances
from app.db import get_session
from app.ledger import (
    STATUS_IMPORTED_EDITED,
    STATUS_MONEY_IMPORTED_EDITED,
    entry_status,
    match_state,
)
from app.models import (
    Account,
    EntryKind,
    Label,
    LedgerEntry,
    LedgerImportOverride,
    Transfer,
)
from app.schemas import (
    EntryLinkOut,
    LedgerCreateRequest,
    LedgerEntryOut,
    LedgerPageOut,
    LedgerUpdateRequest,
    ReconcileMatchRequest,
    ReconciliationOut,
    TransferOut,
    decode_cursor,
    encode_cursor,
)

router = APIRouter(prefix="/api/accounts/{account_id}/ledger", tags=["ledger"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
_DEFAULT_LIMIT = 50
_MAX_LIMIT = 200

# Statuses that attach ``original_*`` originals (any imported row edited after
# import — whether OFX/QFX ``imported`` or Money ``money_imported``).
_EDITED_STATUSES = {STATUS_IMPORTED_EDITED, STATUS_MONEY_IMPORTED_EDITED}


def _build_out(
    entry: LedgerEntry,
    running_balance: Any,
    *,
    overrides: dict[int, LedgerImportOverride],
    labels_by_entry: dict[int, Label],
    recons: dict[int, ReconciliationOut],
    manual: dict[int, EntryLinkOut],
    transfers: dict[int, TransferOut],
) -> LedgerEntryOut:
    source = entry.source.value
    override = overrides.get(entry.id)
    status_value = entry_status(source, override is not None)
    rec = recons.get(entry.id)
    agreed = rec is not None and rec.status == "accepted"
    out = LedgerEntryOut(
        id=entry.id,
        label_id=entry.label_id,
        date=entry.date,
        amount=str(entry.amount),
        kind=entry.kind.value,
        payee=entry.payee,
        memo=entry.memo,
        check_num=entry.check_num,
        source=source,
        status=status_value,
        match_state=match_state(source, agreed),
        running_balance=str(running_balance),
        label=services.label_out(labels_by_entry.get(entry.id)),
        reconciliation=rec,
        manual_match=manual.get(entry.id),
        transfer=transfers.get(entry.id),
    )
    if status_value in _EDITED_STATUSES and override is not None:
        out.original_amount = str(override.original_amount)
        out.original_date = override.original_date
        out.original_payee = override.original_payee
        out.original_memo = override.original_memo
        out.original_check_num = override.original_check_num
        out.original_fitid = override.original_fitid
    return out


async def _transfers_map(
    session: AsyncSession,
    transfers_by_entry: dict[int, list[Transfer]],
) -> dict[int, TransferOut]:
    """Resolve batched transfer legs into ``{entry_id: TransferOut}`` (issue #0037)."""
    if not transfers_by_entry:
        return {}
    pair_ids = {
        eid
        for rows in transfers_by_entry.values()
        for t in rows
        for eid in (t.from_entry_id, t.to_entry_id)
    }
    entries_by_id = await repo.get_ledger_entries(session, list(pair_ids))
    out: dict[int, TransferOut] = {}
    for entry_id, rows in transfers_by_entry.items():
        transfer = rows[0]
        from_entry = entries_by_id.get(transfer.from_entry_id)
        to_entry = entries_by_id.get(transfer.to_entry_id)
        if from_entry is None or to_entry is None:
            continue
        out[entry_id] = TransferOut(
            id=transfer.id,
            from_entry_id=transfer.from_entry_id,
            to_entry_id=transfer.to_entry_id,
            from_account_id=from_entry.account_id,
            to_account_id=to_entry.account_id,
        )
    return out


async def _entry_out(
    session: AsyncSession, entry: LedgerEntry, running_balance: Any
) -> LedgerEntryOut:
    """Build one entry's output (single-entry create/update/reconcile paths).

    Reuses the batched builders with a one-element set — a handful of queries for
    a single row, negligible, and identical semantics to the page path.
    """
    overrides = await repo.get_overrides(session, [entry.id])
    labels_by_entry = await repo.list_entry_labels_many(session, [entry.id])
    recons = await services.reconciliations_for_entries(session, [entry.id])
    manual = await services.manual_matches_for_entries(session, [entry.id])
    transfers: dict[int, TransferOut] = {}
    if entry.kind == EntryKind.TRANSFER:
        transfers = await _transfers_map(
            session, await repo.get_transfers_for_entries(session, [entry.id])
        )
    return _build_out(
        entry,
        running_balance,
        overrides=overrides,
        labels_by_entry=labels_by_entry,
        recons=recons,
        manual=manual,
        transfers=transfers,
    )


async def _require_account(session: AsyncSession, account_id: int) -> Account:
    account = await repo.get_account(session, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="account not found")
    return account


@router.get("", response_model=LedgerPageOut)
@read_safe
async def ledger_page(
    account_id: int,
    session: SessionDep,
    before: Annotated[str | None, Query()] = None,
    after: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=_MAX_LIMIT)] = _DEFAULT_LIMIT,
) -> LedgerPageOut:
    await _require_account(session, account_id)
    before_keyset = decode_cursor(before)
    after_keyset = decode_cursor(after)
    if before_keyset is not None and after_keyset is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="'before' and 'after' cursors are mutually exclusive",
        )
    page = await repo.ledger_page(
        session,
        account_id,
        limit,
        after=after_keyset,
        before=before_keyset,
    )
    balances = running_balances(
        [entry.amount for entry in page.entries], page.balance_before
    )

    # Batch every per-row enrichment (override snapshot, label, reconciliation
    # link, manual match, transfer legs) into a handful of set-based queries
    # instead of ~5 queries per row — this is what makes the register fast on a
    # large/remote ledger (feature #0069).
    entry_ids = [e.id for e in page.entries]
    if entry_ids:
        overrides = await repo.get_overrides(session, entry_ids)
        labels_by_entry = await repo.list_entry_labels_many(session, entry_ids)
        recons = await services.reconciliations_for_entries(session, entry_ids)
        manual = await services.manual_matches_for_entries(session, entry_ids)
        transfers = await _transfers_map(
            session, await repo.get_transfers_for_entries(session, entry_ids)
        )
    else:
        overrides, labels_by_entry, recons, manual, transfers = {}, {}, {}, {}, {}

    entries: list[LedgerEntryOut] = []
    for entry, balance in zip(page.entries, balances, strict=True):
        entries.append(
            _build_out(
                entry,
                balance,
                overrides=overrides,
                labels_by_entry=labels_by_entry,
                recons=recons,
                manual=manual,
                transfers=transfers,
            )
        )
    prev_cursor = None
    if page.has_older and page.entries:
        first = page.entries[0]
        prev_cursor = encode_cursor(first.date, first.id)
    next_cursor = None
    if page.has_newer and page.entries:
        last = page.entries[-1]
        next_cursor = encode_cursor(last.date, last.id)
    return LedgerPageOut(
        account_id=account_id,
        balance_before=str(page.balance_before),
        entries=entries,
        prev_cursor=prev_cursor,
        next_cursor=next_cursor,
    )


async def _validate_label(session: AsyncSession, category_id: int | None) -> None:
    if category_id is not None and await repo.get_label(session, category_id) is None:
        raise HTTPException(status_code=404, detail="label not found")


@router.post("", response_model=LedgerEntryOut, status_code=status.HTTP_201_CREATED)
async def create_ledger(
    account_id: int,
    body: LedgerCreateRequest,
    session: SessionDep,
) -> LedgerEntryOut:
    await _require_account(session, account_id)
    kind = body.kind
    await _validate_label(session, body.label_id)
    if kind == EntryKind.TRANSFER:
        # The URL account is always the From side of a transfer.
        if body.to_account_id is None:
            raise HTTPException(
                status_code=400, detail="a transfer requires a To account"
            )
        if body.to_account_id == account_id:
            raise HTTPException(
                status_code=400,
                detail="the transfer To account must differ from the From account",
            )
        if await repo.get_account(session, body.to_account_id) is None:
            raise HTTPException(status_code=404, detail="To account not found")
        edit = services.build_edit(
            body.date,
            body.amount,
            body.payee or "Transfer",
            body.memo,
            body.check_num,
        )
        entry = await services.create_ledger_entry(
            session,
            account_id,
            edit,
            kind=EntryKind.TRANSFER,
            to_account_id=body.to_account_id,
            label_id=body.label_id,
        )
    else:
        edit = services.build_edit(
            body.date, body.amount, body.payee or "", body.memo, body.check_num
        )
        entry = await services.create_ledger_entry(
            session,
            account_id,
            edit,
            kind=kind,
            label_id=body.label_id,
        )
    running = await repo.balance_through(session, account_id, entry.date, entry.id)
    return await _entry_out(session, entry, running)


@router.patch("/{entry_id}", response_model=LedgerEntryOut)
async def update_ledger(
    account_id: int,
    entry_id: int,
    body: LedgerUpdateRequest,
    session: SessionDep,
) -> LedgerEntryOut:
    entry = await repo.get_ledger_entry(session, entry_id)
    if entry is None or entry.account_id != account_id:
        raise HTTPException(status_code=404, detail="entry not found")
    edits = body.model_dump(exclude_unset=True)
    await _validate_label(session, body.label_id)
    updated = await services.update_ledger_entry(session, entry, edits)
    running = await repo.balance_through(session, account_id, updated.date, updated.id)
    return await _entry_out(session, updated, running)


@router.delete("/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_ledger(
    account_id: int,
    entry_id: int,
    session: SessionDep,
) -> Response:
    entry = await repo.get_ledger_entry(session, entry_id)
    if entry is None or entry.account_id != account_id:
        raise HTTPException(status_code=404, detail="entry not found")
    await services.delete_ledger_entry(session, entry)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---- reconciliation (Phase 6) ------------------------------------------------


async def _require_entry(
    session: AsyncSession, account_id: int, entry_id: int
) -> LedgerEntry:
    entry = await repo.get_ledger_entry(session, entry_id)
    if entry is None or entry.account_id != account_id:
        raise HTTPException(status_code=404, detail="entry not found")
    return entry


def _reconcile_errors(exc: Exception) -> HTTPException:
    """Map reconciliation service errors to HTTP responses."""
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


@router.post("/{entry_id}/reconcile/accept", response_model=LedgerEntryOut)
async def accept_reconciliation(
    account_id: int,
    entry_id: int,
    session: SessionDep,
) -> LedgerEntryOut:
    """Accept a proposed link: the occurrence is entered, the series advances,
    and the ledger keeps the bank's values (the entry is untouched)."""
    entry = await _require_entry(session, account_id, entry_id)
    try:
        entry = await services.accept_occurrence_link(session, entry)
    except ValueError as exc:
        raise _reconcile_errors(exc) from exc
    running = await repo.balance_through(session, account_id, entry.date, entry.id)
    return await _entry_out(session, entry, running)


@router.post("/{entry_id}/reconcile/reject", response_model=LedgerEntryOut)
async def reject_reconciliation(
    account_id: int,
    entry_id: int,
    session: SessionDep,
) -> LedgerEntryOut:
    """Reject a proposed link ("Don't match"); the ledger row returns to normal."""
    entry = await _require_entry(session, account_id, entry_id)
    try:
        entry = await services.reject_occurrence_link(session, entry)
    except ValueError as exc:
        raise _reconcile_errors(exc) from exc
    running = await repo.balance_through(session, account_id, entry.date, entry.id)
    return await _entry_out(session, entry, running)


@router.post("/{entry_id}/reconcile/unmatch", response_model=LedgerEntryOut)
async def unmatch_reconciliation(
    account_id: int,
    entry_id: int,
    session: SessionDep,
) -> LedgerEntryOut:
    """Undo an accepted link (#0428): the occurrence is pending again, the
    series steps back, and the row is left unmatched."""
    entry = await _require_entry(session, account_id, entry_id)
    try:
        entry = await services.unmatch_occurrence_link(session, entry)
    except ValueError as exc:
        raise _reconcile_errors(exc) from exc
    running = await repo.balance_through(session, account_id, entry.date, entry.id)
    return await _entry_out(session, entry, running)


@router.post("/{entry_id}/reconcile/match", response_model=LedgerEntryOut)
async def match_reconciliation(
    account_id: int,
    entry_id: int,
    body: ReconcileMatchRequest,
    session: SessionDep,
) -> LedgerEntryOut:
    """Create/refresh a manual proposed link to a series' current occurrence
    (used by both "Match to bill" and "Match to a different item")."""
    entry = await _require_entry(session, account_id, entry_id)
    try:
        entry = await services.match_entry_to_series(session, entry, body.item_id)
    except (LookupError, ValueError) as exc:
        raise _reconcile_errors(exc) from exc
    running = await repo.balance_through(session, account_id, entry.date, entry.id)
    return await _entry_out(session, entry, running)


@router.post("/{entry_id}/reconcile/manual-accept", response_model=LedgerEntryOut)
async def accept_manual_match(
    account_id: int,
    entry_id: int,
    session: SessionDep,
) -> LedgerEntryOut:
    """Accept a proposed manual-entry match (issue #0035): the bank's imported
    entry stands and the manual copy is deleted, so nothing is double-counted."""
    entry = await _require_entry(session, account_id, entry_id)
    try:
        entry = await services.accept_entry_match(session, entry)
    except LookupError as exc:
        raise _reconcile_errors(exc) from exc
    except ValueError as exc:
        raise _reconcile_errors(exc) from exc
    running = await repo.balance_through(session, account_id, entry.date, entry.id)
    return await _entry_out(session, entry, running)


@router.post("/{entry_id}/reconcile/manual-unmatch", response_model=LedgerEntryOut)
async def unmatch_manual_match(
    account_id: int,
    entry_id: int,
    session: SessionDep,
) -> LedgerEntryOut:
    """Unmatch a proposed manual-entry match (issue #0035): decline it and keep
    the imported and manual rows as separate transactions."""
    entry = await _require_entry(session, account_id, entry_id)
    try:
        entry = await services.unmatch_entry_match(session, entry)
    except LookupError as exc:
        raise _reconcile_errors(exc) from exc
    except ValueError as exc:
        raise _reconcile_errors(exc) from exc
    running = await repo.balance_through(session, account_id, entry.date, entry.id)
    return await _entry_out(session, entry, running)
