"""Cash Flow Forecast assembly — one consistent forward projection (feature #0027).

Shared by the HTTP router (:mod:`app.api.forecast`) and the agent's
``read_forecast`` tool so the chart, the grid, and the chat agent can never
disagree on the schedule. Projection math stays in the pure
:mod:`app.forecast` module; this layer only gathers repositories' inputs and
shapes the response. ``account_ids`` is an optional filter used by the agent to
"check/uncheck accounts" on the read side.
"""

from __future__ import annotations

import datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

import app.forecast as forecast
import app.repositories as repo
from app import clock
from app.recurring import pending_after_elapsed
from app.schemas import (
    ForecastAccountSeries,
    ForecastDailyBalance,
    ForecastResponse,
    ForecastSpan,
    ForecastTransaction,
)


async def build_forecast(
    session: AsyncSession,
    start: datetime.date,
    end: datetime.date,
    account_ids: list[int] | None = None,
    *,
    payoffs_today: bool = False,
) -> ForecastResponse:
    """Project the schedule into ``[start, end]``, starting at today."""
    if end < start:
        raise ValueError("end must not be before start")
    today = clock.today()

    def _selected(account_id: int) -> bool:
        return account_ids is None or account_id in account_ids

    series_inputs: list[forecast.Series] = []
    items = [
        item
        for item in await repo.list_recurring(session)
        if _selected(item.account_id)
        or (item.to_account_id is not None and _selected(item.to_account_id))
    ]
    overrides = await repo.override_amounts(session, [item.id for item in items])
    for item in items:
        payee = await repo.get_payee(session, item.payee_id)
        account = await repo.get_account(session, item.account_id)
        destination = (
            await repo.get_account(session, item.to_account_id)
            if item.to_account_id is not None
            else None
        )
        seed = await repo.get_pending_occurrence(session, item.id)
        effective_seed = seed.due_date if seed is not None else None
        remaining = item.remaining_count
        if item.budget_only:
            effective_seed, remaining = pending_after_elapsed(
                effective_seed, item.frequency, remaining, today, item.anchor_day
            )
        series_inputs.append(
            forecast.Series(
                item_id=item.id,
                kind=item.kind.value,
                amount=item.amount,
                frequency=item.frequency,
                payee=payee.name if payee is not None else "Transfer",
                account_id=item.account_id,
                to_account_id=item.to_account_id,
                to_account_name=destination.name if destination is not None else None,
                account_name=account.name if account is not None else "(unknown)",
                seed_date=effective_seed,
                remaining_count=remaining,
                anchor_day=item.anchor_day,
                overrides=overrides.get(item.id, {}),
            )
        )

    account_inputs: list[forecast.Account] = []
    for account in await repo.list_bank_accounts(session):
        if not _selected(account.id):
            continue
        account_inputs.append(
            forecast.Account(
                account_id=account.id,
                name=account.name,
                current_balance=await repo.account_balance(
                    session, account.id, asof=today
                ),
            )
        )

    # Credit cards: a configured card becomes a two-payoff cash line; an
    # unconfigured card stays flat at its current-day balance.
    payoffs: list[forecast.ProjectedTxn] = []
    for account in await repo.list_credit_accounts(session):
        if not _selected(account.id):
            continue
        close_day = account.statement_close_day
        due_day = account.payment_due_day
        stmt_balance = account.statement_balance
        if (
            close_day is not None
            and due_day is not None
            and stmt_balance is not None
            and stmt_balance < 0
        ):
            current_owed = -stmt_balance
            lc = forecast.last_close(today, close_day)
            owed_at_last_close = -await repo.account_balance(
                session, account.id, asof=lc
            )
            # Posted vs scheduled (issue #0163): only credits dated on/before
            # today have actually been applied by the bank. A future-dated credit
            # the user entered — a transfer's card leg — is a payment still to
            # come, and its bank leg is already projected on that account's line,
            # so it nets out of the payoff instead of being modeled a second time.
            paid_since_close = await repo.sum_credits_after(
                session, account.id, lc, through=today
            )
            scheduled_payments = await repo.sum_credits_after(
                session, account.id, today
            )
            plan = forecast.cc_payoff(
                close_day=close_day,
                due_day=due_day,
                current_owed=current_owed,
                owed_at_last_close=owed_at_last_close,
                paid_since_close=paid_since_close,
                today=today,
                scheduled_payments=scheduled_payments,
            )
            account_inputs.append(
                forecast.Account(
                    account_id=account.id,
                    name=account.name,
                    kind="credit",
                    current_balance=Decimal("0.00"),
                )
            )
            for which, amount, due in (
                (1, plan.payment1, plan.payment1_due),
                (2, plan.payment2, plan.payment2_due),
            ):
                # A zero payment is not a payment: an already-settled statement
                # half must not draw a phantom $0.00 "Card payment" grid row
                # (issue #0163).
                if amount == 0:
                    continue
                payoffs.append(
                    forecast.ProjectedTxn(
                        item_id=forecast.cc_payoff_item_id(account.id, which),
                        kind=forecast.CREDIT_PAYMENT_KIND,
                        due_date=due,
                        amount=-amount,
                        payee="Card payment",
                        account_id=account.id,
                        account_name=account.name,
                        projection_date=due,
                    )
                )
        else:
            account_inputs.append(
                forecast.Account(
                    account_id=account.id,
                    name=account.name,
                    kind="credit",
                    current_balance=await repo.account_balance(
                        session, account.id, asof=today
                    ),
                )
            )

    register_inputs: list[forecast.RegisterTxn] = []
    for account in await repo.list_bank_accounts(session):
        if not _selected(account.id):
            continue
        account_name = account.name if account.name else "(unknown)"
        for entry in await repo.list_future_ledger_entries(session, account.id, today):
            register_inputs.append(
                forecast.RegisterTxn(
                    entry_id=entry.id,
                    account_id=account.id,
                    date=entry.date,
                    amount=entry.amount,
                    payee=entry.payee,
                    account_name=account_name,
                )
            )

    result = forecast.build_forecast(
        series_inputs,
        register_inputs,
        account_inputs,
        start,
        end,
        payoffs,
        today=today,
        payoffs_today=payoffs_today,
    )

    return ForecastResponse(
        span=ForecastSpan(start=result.span_start, end=result.span_end),
        transactions=[
            ForecastTransaction(
                item_id=t.item_id,
                kind=t.kind,
                due_date=t.due_date,
                projection_date=t.projection_date,
                amount=str(t.amount),
                payee=t.payee,
                account_id=t.account_id,
                account_name=t.account_name,
            )
            for t in result.transactions
            if _selected(t.account_id)
        ],
        accounts=[
            ForecastAccountSeries(
                account_id=a.account_id,
                account_name=a.account_name,
                kind=a.kind,
                current_balance=str(a.current_balance),
                daily=[
                    ForecastDailyBalance(date=p.date, balance=str(p.balance))
                    for p in a.daily
                ],
            )
            for a in result.accounts
        ],
    )
