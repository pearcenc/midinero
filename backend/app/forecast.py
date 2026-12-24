"""Pure cash-flow forecast projection (feature #0027 / stories #0028, #0036).

Given the date span plus the accounts, recurring series, and already-entered
register transactions, this module produces one consistent forecast:

* the **projected transactions** — every occurrence of every active recurring
  series whose projection date lands in the span, **including every overdue
  unpaid occurrence on today** (#0385), retaining its original due date, plus every
  **already-entered register transaction dated after today** (a future-dated
  manual/imported entry) projected as a discrete transaction at its date;
* a **per-account daily balance series** — for every calendar day in the span,
  the account's balance as of today (opening + entries dated on or before today)
  plus the running effect of that account's projected transactions;
* the **aggregate series** is not computed here — the client sums the per-account
  daily series it selects (account toggles are a client-side #0032 concern, so
  adding/removing an account never needs a refetch).

Overdue bills, future-dated register entries, and recurring occurrences all flow
through the same pure projection and daily series, so the chart and the grid can
never disagree (the #0028 guarantee).

These functions are pure: no ``db`` imports and no I/O, so they are unit-tested to
100% line coverage without a database (``docs/testing.md`` doctrine). The API
router (:mod:`app.api.forecast`) supplies the inputs from the repositories and
maps the results to the response schema.
"""

from __future__ import annotations

import calendar
import datetime
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal

from app.cadence import add_months
from app.recurring import effective_amount, occurrence_dates

__all__ = [
    "Account",
    "AccountSeries",
    "CcPayoff",
    "CREDIT_PAYMENT_KIND",
    "DailyPoint",
    "ForecastResult",
    "ProjectedTxn",
    "RegisterTxn",
    "Series",
    "build_forecast",
    "cc_payoff",
    "cc_payoff_item_id",
    "daily_balances",
    "last_close",
    "next_due_day",
    "project_register",
    "project_transactions",
]

# The synthetic kind for a credit card's two statement-payoff payments. Unlike a
# bill/deposit occurrence (positive item id) or a register entry (negated ledger
# entry id), a credit-payment row must never be actionable — the API/grid treat
# it as display-only — so it gets its own kind and a dedicated reserved id range.
CREDIT_PAYMENT_KIND = "credit_payment"

# Reserved item_id base for synthetic credit-card payoff payments. Far outside
# any recurring-series id (>= 1) and any negated ledger-entry id (a small
# negative), so a credit-payment row can never collide with either.
_CREDIT_PAYMENT_ID_BASE = 900_000_000


def cc_payoff_item_id(account_id: int, which: int) -> int:
    """The reserved, collision-proof item id for a card's *which*-th payoff
    (``which`` in ``{1, 2}``). Negative and huge-magnitude by construction; the
    ``account_id * 10`` stride keeps both payments of every account distinct."""
    return -(_CREDIT_PAYMENT_ID_BASE + account_id * 10 + which)


@dataclass(frozen=True)
class Series:
    """One active recurring series, as the projection consumes it.

    ``amount`` is the positive scheduled magnitude (the sign is implied by
    ``kind``). ``frequency`` is the stable cadence key. ``seed_date`` is the
    earliest **pending** occurrence's due date — the series' current, unrecorded
    one — or ``None`` for a series with nothing left to project (e.g. a finished
    finite series), which yields no transactions. The seed may sit **before**
    today when the pending occurrence is overdue; it is still projected (see
    :func:`project_transactions`). ``remaining_count`` is how many occurrences a
    finite series has left, counting the seed; ``None`` is open-ended (#0324).
    ``overrides`` maps a due date to that one occurrence's positive amount; every
    other occurrence projects at ``amount`` (#0318).
    """

    item_id: int
    kind: str
    amount: Decimal
    frequency: str
    payee: str
    account_id: int
    account_name: str
    to_account_id: int | None = None
    to_account_name: str | None = None
    seed_date: datetime.date | None = None
    anchor_day: int | None = None
    remaining_count: int | None = None
    overrides: Mapping[datetime.date, Decimal] = field(default_factory=dict)


@dataclass(frozen=True)
class ProjectedTxn:
    """One occurrence: original identity date and effective balance date (#0385).

    ``amount`` is signed by kind. ``projection_date`` clamps overdue dates to
    today, while ``due_date`` remains the schedule/override/action key.
    """

    item_id: int
    kind: str
    due_date: datetime.date
    projection_date: datetime.date
    amount: Decimal
    payee: str
    account_id: int
    account_name: str


@dataclass(frozen=True)
class RegisterTxn:
    """A register transaction already entered, to be projected as a discrete
    one-time transaction at its date (e.g. a future-dated manual entry).

    ``entry_id`` is the ledger entry's id; the projection uses it (negated) so a
    register transaction's item identity never collides with a recurring series'
    positive item id. ``amount`` is signed (bill/expense negative, income
    positive).
    """

    entry_id: int
    account_id: int
    date: datetime.date
    amount: Decimal
    payee: str
    account_name: str


@dataclass(frozen=True)
class Account:
    """An account in the forecast, with its balance as of today.

    ``current_balance`` is the account's opening balance plus the ledger sum of
    entries dated **on or before today** — the anchor the daily series builds
    forward from. Future-dated register entries are projected separately (see
    :func:`project_register`), never pre-summed into this anchor, so the two do
    not double-count. ``kind`` distinguishes the cash-flow **bank** accounts
    (``"bank"``) from credit cards (``"credit"``). A configured credit card
    (with statement-cycle fields + statement balance) has its ``current_balance``
    set to zero and carries synthetic ``credit_payment`` outflows, so its daily
    series accumulates the remaining payments below zero; an
    unconfigured card carries no payoffs and its series stays flat at the
    current-day balance.
    """

    account_id: int
    name: str
    current_balance: Decimal
    kind: str = "bank"


@dataclass(frozen=True)
class DailyPoint:
    """The account's forecast balance on one calendar day."""

    date: datetime.date
    balance: Decimal


@dataclass(frozen=True)
class AccountSeries:
    """Per-account daily balance across the whole span."""

    account_id: int
    account_name: str
    current_balance: Decimal
    kind: str = "bank"
    daily: list[DailyPoint] = field(default_factory=list)


@dataclass(frozen=True)
class ForecastResult:
    """The full projection: span, transactions, and per-account daily series."""

    span_start: datetime.date
    span_end: datetime.date
    transactions: list[ProjectedTxn]
    accounts: list[AccountSeries]


def _signed(kind: str, magnitude: Decimal) -> Decimal:
    """The signed magnitude of one occurrence (bills negative, deposits positive)."""
    return -magnitude if kind == "bill" else magnitude


def project_transactions(
    series: Series,
    start: datetime.date,
    end: datetime.date,
    *,
    today: datetime.date,
) -> list[ProjectedTxn]:
    """Project pending occurrences by effective date, retaining due-date identity.

    Each overdue occurrence lands on today (#0385). Finite counts, cadence
    anchors and overrides still use the original due date.
    """
    if series.seed_date is None:
        return []
    outgoing = [
        ProjectedTxn(
            item_id=series.item_id,
            kind=series.kind,
            due_date=due,
            projection_date=max(due, today),
            amount=_signed(
                series.kind, effective_amount(series.amount, series.overrides, due)
            ),
            payee=series.payee,
            account_id=series.account_id,
            account_name=series.account_name,
        )
        for due in occurrence_dates(
            series.seed_date,
            series.frequency,
            limit=series.remaining_count,
            until=end,
            anchor_day=series.anchor_day,
        )
        if start <= max(due, today) <= end
    ]

    if series.to_account_id is None:
        return outgoing
    return [
        leg
        for txn in outgoing
        for leg in (
            txn,
            ProjectedTxn(
                item_id=txn.item_id,
                kind="deposit",
                due_date=txn.due_date,
                projection_date=txn.projection_date,
                amount=-txn.amount,
                payee=txn.payee,
                account_id=series.to_account_id,
                account_name=series.to_account_name or "(unknown)",
            ),
        )
    ]


def project_register(
    register: list[RegisterTxn],
    start: datetime.date,
    end: datetime.date,
) -> list[ProjectedTxn]:
    """Project already-entered register transactions within the span.

    Each future-dated register entry becomes exactly one discrete transaction at
    its own date (the bank's real money, already committed), folded into the same
    daily balance series as recurring occurrences so the chart and grid agree.
    ``kind`` is derived from the signed amount; ``item_id`` is the (negated)
    ledger entry id so it never collides with a recurring series' item id.
    """
    out: list[ProjectedTxn] = []
    for txn in register:
        if not (start <= txn.date <= end):
            continue
        kind = "deposit" if txn.amount > 0 else "bill"
        out.append(
            ProjectedTxn(
                item_id=-txn.entry_id,
                kind=kind,
                due_date=txn.date,
                amount=txn.amount,
                payee=txn.payee,
                account_id=txn.account_id,
                account_name=txn.account_name,
                projection_date=txn.date,
            )
        )
    return out


def daily_balances(
    account: Account,
    txns: list[ProjectedTxn],
    start: datetime.date,
    end: datetime.date,
) -> list[DailyPoint]:
    """Per-day balance = balance-as-of-today plus the cumulative projected effect.

    Yields one :class:`DailyPoint` per calendar day in ``[start, end]``
    (inclusive). Day *d* includes every projected amount whose projection date
    is on or before *d*. Days before the
    first projected occurrence — and, for spans that start before today, days in
    the past — hold the balance-as-of-today flat.
    """
    by_date: dict[datetime.date, Decimal] = {}
    for txn in txns:
        by_date[txn.projection_date] = (
            by_date.get(txn.projection_date, Decimal("0")) + txn.amount
        )
    running = account.current_balance + sum(
        (amount for date, amount in by_date.items() if date < start), Decimal("0")
    )
    out: list[DailyPoint] = []
    day = start
    while day <= end:
        running = running + by_date.get(day, Decimal("0"))
        out.append(DailyPoint(day, running))
        day = day + datetime.timedelta(days=1)
    return out


@dataclass(frozen=True)
class CcPayoff:
    """The reconciled two-payoff projection for one configured credit card.

    ``last_close`` is the most recent statement-close date on/before ``today``;
    ``payment1``/``payment2`` are the two positive payoff amounts
    (summing to the debt remaining after scheduled payments) and ``payment1_due``/
    ``payment2_due`` are the next two payment-due dates at/after ``today``.
    """

    last_close: datetime.date
    payment1: Decimal
    payment2: Decimal
    payment1_due: datetime.date
    payment2_due: datetime.date


def _last_day_in_month(year: int, month: int) -> int:
    """The number of days in ``year-month`` (28–31), for month-end clamping."""
    return calendar.monthrange(year, month)[1]


def _close_date(year: int, month: int, day: int) -> datetime.date:
    """The actual statement-close/payment-due date for ``day`` in ``year-month``.

    Days 1–28 map directly (a date always exists). Days 29–31 map to the last
    day of the month (``min(day, days_in_month)``), so an Apple-style card that
    closes on the *last day* of the month configures ``day=31`` and clamps to
    30 (Apr/Jun/…), 29 (leap Feb), or 28 (Feb) as appropriate.
    """
    return datetime.date(year, month, min(day, _last_day_in_month(year, month)))


def last_close(today: datetime.date, close_day: int) -> datetime.date:
    """The most recent statement-close date on/before ``today`` with
    ``day == close_day`` (1–28 exact; 29–31 = last day of that month).

    Always lands in the current or previous month, so the derived date exists.
    """
    cand = _close_date(today.year, today.month, close_day)
    if cand <= today:
        return cand
    prev = add_months(_close_date(today.year, today.month, 1), -1)
    return _close_date(prev.year, prev.month, close_day)


def next_due_day(today: datetime.date, due_day: int) -> datetime.date:
    """The smallest date at/after ``today`` with ``day == due_day`` (1–28 exact;
    29–31 = last day of that month)."""
    cand = _close_date(today.year, today.month, due_day)
    if cand >= today:
        return cand
    nxt = add_months(_close_date(today.year, today.month, 1), 1)
    return _close_date(nxt.year, nxt.month, due_day)


def cc_payoff(
    *,
    close_day: int,
    due_day: int,
    current_owed: Decimal,
    owed_at_last_close: Decimal,
    paid_since_close: Decimal,
    today: datetime.date,
    scheduled_payments: Decimal = Decimal("0"),
) -> CcPayoff:
    """Reconcile a configured credit card's two statement-payoff payments.

    All money arguments are **positive "owed" magnitudes** (the caller converts
    the card's signed balances to positive owed — Chase's QFX reports owed as
    negative, so the API negates it). ``current_owed`` is the authoritative
    bank-reported amount still owed; ``owed_at_last_close`` is the ledger-derived
    amount owed at the last statement close; ``paid_since_close`` is the total of
    payment credits **already posted** after that close (the bank applies payments
    to the current statement, net-credits reconciliation).

    ``scheduled_payments`` is the total the user has already entered as
    future-dated credits on the card — a transfer's card leg, say. Those are real
    money already on the calendar, and the *bank* side of the move is projected
    on its own account line, so modeling them again here would draw the same
    payment twice (issue #0163). They therefore reduce the amount still to model:
    ``remaining = max(0, current_owed - scheduled_payments)``, and a card the user
    has already scheduled in full projects no synthetic payment at all.

    ``Payment1`` is the current bill's still-unpaid portion (clamped to
    ``remaining`` so the two payments always sum exactly to ``remaining``):
    ``max(0, owed_at_last_close - paid_since_close - scheduled_payments)``.
    Scheduled payments settle the current statement first, then reduce
    ``Payment2``, the remainder (#0393). Due dates are the next two payment-due
    days at/after ``today``.
    """
    lc = last_close(today, close_day)
    remaining = max(Decimal("0"), current_owed - scheduled_payments)
    payment1 = max(
        Decimal("0"), owed_at_last_close - paid_since_close - scheduled_payments
    )
    payment1 = min(payment1, remaining)
    payment2 = max(Decimal("0"), remaining - payment1)
    due1 = next_due_day(today, due_day)
    due2 = next_due_day(due1 + datetime.timedelta(days=1), due_day)
    return CcPayoff(
        last_close=lc,
        payment1=payment1,
        payment2=payment2,
        payment1_due=due1,
        payment2_due=due2,
    )


def build_forecast(
    series: list[Series],
    register: list[RegisterTxn],
    accounts: list[Account],
    start: datetime.date,
    end: datetime.date,
    payoffs: list[ProjectedTxn] | None = None,
    *,
    today: datetime.date,
    payoffs_today: bool = False,
) -> ForecastResult:
    """Compose the whole forecast from the pure pieces.

    ``series`` is every active recurring series; ``register`` is every
    already-entered register transaction to project (the API supplies those dated
    after today); ``accounts`` is every account in scope with its
    balance-as-of-today. ``payoffs`` are the synthetic two-payoff
    ``kind="credit_payment"`` transactions the API builds for configured credit
    cards (each a cumulative cash-outflow step on its card's line: the card's
    daily series starts at $0 and steps DOWN by each payment to the amount owed).
    Recurring occurrences, overdue pending occurrences, register transactions,
    and payoffs are gathered by projection date, original due date, then item.
    With ``payoffs_today``, payoffs land today and carry into later spans.
    Each account gets its daily series from its own transactions. Account
    series are returned in the order given; the router owns display ordering.
    """
    transactions: list[ProjectedTxn] = []
    for s in series:
        transactions.extend(project_transactions(s, start, end, today=today))
    transactions.extend(project_register(register, start, end))
    if payoffs_today:
        transactions.extend(
            replace(t, due_date=today, projection_date=today) for t in payoffs or []
        )
    elif payoffs:
        transactions.extend(t for t in payoffs if start <= t.due_date <= end)
    transactions.sort(key=lambda t: (t.projection_date, t.due_date, t.item_id))
    series_out: list[AccountSeries] = []
    for acc in accounts:
        acc_txns = [t for t in transactions if t.account_id == acc.account_id]
        series_out.append(
            AccountSeries(
                account_id=acc.account_id,
                account_name=acc.name,
                current_balance=acc.current_balance,
                kind=acc.kind,
                daily=daily_balances(acc, acc_txns, start, end),
            )
        )
    return ForecastResult(
        span_start=start,
        span_end=end,
        transactions=[t for t in transactions if start <= t.projection_date <= end],
        accounts=series_out,
    )
