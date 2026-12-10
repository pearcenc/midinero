"""Accounts API — create, list, read, delete accounts, manage identifiers, and
record a HELOC's terms and dated lender snapshots (feature #0175)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

import app.repositories as repo
from app import clock
from app.authz import read_safe
from app.db import get_session
from app.heloc import (
    SNAPSHOT_STALE_AFTER_DAYS,
    account_credit,
    amount_owed,
    available_credit,
    is_snapshot_stale,
    utilization,
)
from app.models import Account, AccountKind, HelocSnapshot
from app.money import decimal_str, money_str, rate_str, to_decimal
from app.schemas import (
    AccountCreate,
    AccountOut,
    AccountUpdate,
    HelocDerivedOut,
    HelocDetailOut,
    HelocSnapshotOut,
    HelocSnapshotSubmit,
    IdentifierCreate,
    IdentifierOut,
)

router = APIRouter(prefix="/api/accounts", tags=["accounts"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _account_out(account: Account, current_balance: object) -> AccountOut:
    return AccountOut(
        id=account.id,
        name=account.name,
        kind=account.kind,
        institution_name=account.institution_name,
        opening_balance=str(account.opening_balance or "0"),
        current_balance=str(current_balance) if current_balance is not None else None,
        statement_close_day=account.statement_close_day,
        payment_due_day=account.payment_due_day,
        statement_balance=(
            str(account.statement_balance)
            if account.statement_balance is not None
            else None
        ),
        statement_balance_asof=account.statement_balance_asof,
        credit_limit=(
            money_str(account.credit_limit)
            if account.credit_limit is not None
            else None
        ),
        # A rate is not money: its stored precision (e.g. 7.375%) is meaningful,
        # so it is serialized plainly rather than quantized to cents.
        interest_rate=(
            rate_str(account.interest_rate)
            if account.interest_rate is not None
            else None
        ),
    )


def _snapshot_out(snapshot: HelocSnapshot) -> HelocSnapshotOut:
    def money(value: Decimal | None) -> str | None:
        return money_str(value) if value is not None else None

    return HelocSnapshotOut(
        id=snapshot.id,
        account_id=snapshot.account_id,
        as_of=snapshot.as_of,
        amount_due=money(snapshot.amount_due),
        next_due_date=snapshot.next_due_date,
        payoff_amount=money(snapshot.payoff_amount),
        payoff_through_date=snapshot.payoff_through_date,
        interest_ytd=money(snapshot.interest_ytd),
        interest_prior_year=money(snapshot.interest_prior_year),
        late_fees=money(snapshot.late_fees),
    )


def _heloc_detail(
    account: Account,
    balance: Decimal,
    snapshot: HelocSnapshot | None,
    today: date,
) -> HelocDetailOut:
    """Compose the HELOC view from its three unblended sources (story #0179).

    ``derived`` restates the shared signed balance and the pure derivations over
    it; ``snapshot`` is the latest lender report verbatim, or ``None``. Nothing
    here rewrites a stored value.
    """
    limit = account.credit_limit
    availability = available_credit(limit, balance)
    used = utilization(limit, balance)
    return HelocDetailOut(
        account=_account_out(account, balance),
        derived=HelocDerivedOut(
            balance=money_str(balance),
            amount_owed=money_str(amount_owed(balance)),
            account_credit=money_str(account_credit(balance)),
            available_credit=(
                money_str(availability) if availability is not None else None
            ),
            utilization_percent=decimal_str(used) if used is not None else None,
        ),
        snapshot=_snapshot_out(snapshot) if snapshot is not None else None,
        snapshot_stale=is_snapshot_stale(
            snapshot.as_of if snapshot is not None else None, today
        ),
        stale_after_days=SNAPSHOT_STALE_AFTER_DAYS,
    )


async def _require_heloc(session: AsyncSession, account_id: int) -> Account:
    account = await repo.get_account(session, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="account not found")
    if account.kind != AccountKind.HELOC:
        raise HTTPException(status_code=400, detail="account is not a HELOC")
    return account


@router.get("", response_model=list[AccountOut])
@read_safe
async def list_accounts(session: SessionDep) -> list[AccountOut]:
    accounts = await repo.list_accounts(session)
    out: list[AccountOut] = []
    for account in accounts:
        balance = await repo.account_balance(session, account.id)
        out.append(_account_out(account, balance))
    return out


@router.post("", response_model=AccountOut, status_code=status.HTTP_201_CREATED)
async def create_account(body: AccountCreate, session: SessionDep) -> AccountOut:
    opening_balance = (
        to_decimal(body.opening_balance) if body.opening_balance is not None else None
    )
    # A new credit card defaults its statement cycle to close-26 / due-24; the
    # caller may still override with explicit values (AC.1).
    is_credit = body.kind.value == "credit"
    account = await repo.create_account(
        session,
        name=body.name,
        kind=body.kind.value,
        institution_name=body.institution_name,
        opening_balance=opening_balance,
        statement_close_day=body.statement_close_day
        if body.statement_close_day is not None
        else (26 if is_credit else None),
        payment_due_day=body.payment_due_day
        if body.payment_due_day is not None
        else (24 if is_credit else None),
        credit_limit=(
            to_decimal(body.credit_limit) if body.credit_limit is not None else None
        ),
        interest_rate=(
            to_decimal(body.interest_rate) if body.interest_rate is not None else None
        ),
    )
    await session.commit()
    return _account_out(account, None)


@router.patch("/{account_id}", response_model=AccountOut)
async def update_account(
    account_id: int, body: AccountUpdate, session: SessionDep
) -> AccountOut:
    account = await repo.get_account(session, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="account not found")
    updates = body.model_dump(exclude_unset=True)
    if updates.get("opening_balance") is not None:
        updates["opening_balance"] = to_decimal(str(updates["opening_balance"]))
    # HELOC terms: an explicit null clears the term, a string sets it exactly.
    for term in ("credit_limit", "interest_rate"):
        if updates.get(term) is not None:
            updates[term] = to_decimal(str(updates[term]))
    updated = await repo.update_account(session, account, updates)
    await session.commit()
    balance = await repo.account_balance(session, account_id)
    return _account_out(updated, balance)


@router.get("/{account_id}", response_model=AccountOut)
@read_safe
async def get_account(account_id: int, session: SessionDep) -> AccountOut:
    account = await repo.get_account(session, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="account not found")
    balance = await repo.account_balance(session, account_id)
    return _account_out(account, balance)


@router.delete("/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(account_id: int, session: SessionDep) -> Response:
    deleted = await repo.delete_account(session, account_id)
    await session.commit()
    if not deleted:
        raise HTTPException(status_code=404, detail="account not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---- HELOC terms & lender snapshots (stories #0178, #0179) ------------------


@router.get("/{account_id}/heloc", response_model=HelocDetailOut)
@read_safe
async def get_heloc_detail(account_id: int, session: SessionDep) -> HelocDetailOut:
    """The composed HELOC view: ledger balance, derivations, latest lender
    snapshot, and whether that snapshot is stale."""
    account = await _require_heloc(session, account_id)
    balance = await repo.account_balance(session, account_id)
    snapshot = await repo.latest_heloc_snapshot(session, account_id)
    return _heloc_detail(account, balance, snapshot, clock.today())


@router.get("/{account_id}/heloc/snapshots", response_model=list[HelocSnapshotOut])
@read_safe
async def list_heloc_snapshots(
    account_id: int, session: SessionDep
) -> list[HelocSnapshotOut]:
    """Every dated lender snapshot for the account, newest first."""
    await _require_heloc(session, account_id)
    snapshots = await repo.list_heloc_snapshots(session, account_id)
    return [_snapshot_out(s) for s in snapshots]


@router.post(
    "/{account_id}/heloc/snapshots",
    response_model=HelocDetailOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_heloc_snapshot(
    account_id: int, body: HelocSnapshotSubmit, session: SessionDep
) -> HelocDetailOut:
    """Record the current lender-reported figures, atomically with the terms.

    Terms (credit limit, annual rate) update in place on the account; the dated
    figures append a **new** snapshot so nothing that was reported before is
    rewritten. Both happen in one transaction: a rejected submission leaves no
    partial change. Sentinel dates were already normalized to absent by
    ``HelocSnapshotIn`` at the request boundary.
    """
    account = await _require_heloc(session, account_id)

    def money(value: str | None) -> Decimal | None:
        return to_decimal(value) if value is not None else None

    # ``exclude_unset`` distinguishes "clear this term" (explicit null) from
    # "leave it alone" (field absent), the same contract as PATCH /accounts.
    submitted = body.model_dump(exclude_unset=True)
    term_updates: dict[str, object] = {
        term: money(getattr(body, term))
        for term in ("credit_limit", "interest_rate")
        if term in submitted
    }
    if term_updates:
        await repo.update_account(session, account, term_updates)

    snapshot = await repo.create_heloc_snapshot(
        session,
        account_id=account_id,
        as_of=body.as_of,
        amount_due=money(body.amount_due),
        next_due_date=body.next_due_date,
        payoff_amount=money(body.payoff_amount),
        payoff_through_date=body.payoff_through_date,
        interest_ytd=money(body.interest_ytd),
        interest_prior_year=money(body.interest_prior_year),
        late_fees=money(body.late_fees),
    )
    await session.commit()
    balance = await repo.account_balance(session, account_id)
    return _heloc_detail(account, balance, snapshot, clock.today())


@router.get("/{account_id}/identifiers", response_model=list[IdentifierOut])
@read_safe
async def list_identifiers(account_id: int, session: SessionDep) -> list[IdentifierOut]:
    if await repo.get_account(session, account_id) is None:
        raise HTTPException(status_code=404, detail="account not found")
    identifiers = await repo.list_identifiers(session, account_id)
    return [
        IdentifierOut(
            id=i.id,
            account_id=i.account_id,
            kind=i.kind,
            routing_number=i.routing_number,
            account_number=i.account_number,
            institution_id=i.institution_id,
        )
        for i in identifiers
    ]


@router.post(
    "/{account_id}/identifiers",
    response_model=IdentifierOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_identifier(
    account_id: int, body: IdentifierCreate, session: SessionDep
) -> IdentifierOut:
    if await repo.get_account(session, account_id) is None:
        raise HTTPException(status_code=404, detail="account not found")
    existing = await repo.get_identifier(
        session,
        kind=body.kind.value,
        routing_number=body.routing_number,
        account_number=body.account_number,
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="identifier already bound")
    identifier = await repo.create_identifier(
        session,
        account_id=account_id,
        kind=body.kind.value,
        routing_number=body.routing_number,
        account_number=body.account_number,
        institution_id=body.institution_id,
    )
    await session.commit()
    return IdentifierOut(
        id=identifier.id,
        account_id=identifier.account_id,
        kind=identifier.kind,
        routing_number=identifier.routing_number,
        account_number=identifier.account_number,
        institution_id=identifier.institution_id,
    )
