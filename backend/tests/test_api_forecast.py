"""DB-free unit tests for the forecast API router (#0028).

Monkeypatches the router's repository reads with deterministic fixtures and
asserts the endpoint maps the pure projection onto the response schema (plus the
``end < start`` guard).
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException

from app import clock, forecast_service
from app.api import forecast as forecast_api
from app.models import (
    OccurrenceStatus,
    RecurringItem,
    RecurringKind,
    RecurringOccurrence,
)
from app.schemas import ForecastResponse

pytestmark = pytest.mark.usefixtures("no_overrides")


class _Session:
    async def commit(self) -> None:
        pass

    async def flush(self) -> None:
        pass


def _item(i: int, *, kind: RecurringKind = RecurringKind.BILL) -> RecurringItem:
    return RecurringItem(
        id=i,
        kind=kind,
        payee_id=1,
        account_id=1,
        amount=Decimal("12.50"),
        frequency="monthly",
        next_date=date(2026, 3, 15),
        remaining_count=None,
        memo=None,
        active=True,
    )


def _occurrence(due: date) -> RecurringOccurrence:
    return RecurringOccurrence(
        id=1,
        item_id=1,
        seq=0,
        due_date=due,
        scheduled_amount=Decimal("12.50"),
        status=OccurrenceStatus.PENDING,
    )


def _payee(name: str) -> object:
    from app.models import Payee

    return Payee(id=1, name=name)


def _account(account_id: int, name: str, kind: str) -> object:
    from app.models import Account, AccountKind

    return Account(id=account_id, name=name, kind=AccountKind(kind))


def _stub_repo(
    monkeypatch,
    *,
    seed_date: date,
    bank_balance: str,
    credit_accounts: list | None = None,
) -> None:
    async def fake_list(_session):
        return [_item(1), _item(2, kind=RecurringKind.DEPOSIT)]

    async def fake_payee(_session, _payee_id):
        return _payee("ACME")

    async def fake_account(_session, account_id):
        return _account(account_id, "Checking", "checking")

    async def fake_seed(_session, item_id):
        return _occurrence(seed_date)

    async def fake_bank_accounts(_session):
        return [_account(1, "Checking", "checking")]

    async def fake_credit_accounts(_session):
        return list(credit_accounts or [])

    async def fake_balance(_session, _account_id, asof=None):
        return Decimal(bank_balance)

    async def fake_future(_session, _account_id, after):
        return []

    async def fake_credits(_session, _account_id, after):
        return Decimal("0")

    monkeypatch.setattr(forecast_service.repo, "list_recurring", fake_list)
    monkeypatch.setattr(forecast_service.repo, "get_payee", fake_payee)
    monkeypatch.setattr(forecast_service.repo, "get_account", fake_account)
    monkeypatch.setattr(forecast_service.repo, "get_pending_occurrence", fake_seed)
    monkeypatch.setattr(forecast_service.repo, "list_bank_accounts", fake_bank_accounts)
    monkeypatch.setattr(
        forecast_service.repo, "list_credit_accounts", fake_credit_accounts
    )
    monkeypatch.setattr(forecast_service.repo, "account_balance", fake_balance)
    monkeypatch.setattr(
        forecast_service.repo, "list_future_ledger_entries", fake_future
    )
    monkeypatch.setattr(forecast_service.repo, "sum_credits_after", fake_credits)


async def test_get_forecast_maps_projection_to_schema(monkeypatch) -> None:
    today = clock.today()
    # A seed in the future so the endpoint (which starts at real today) projects.
    seed = today + timedelta(days=15)
    start = today
    end = today + timedelta(days=60)
    _stub_repo(monkeypatch, seed_date=seed, bank_balance="500")
    got = await forecast_api.get_forecast(start=start, end=end, session=_Session())
    assert isinstance(got, ForecastResponse)
    assert got.span.start == start
    assert got.span.end == end
    # monthly cadence from a future seed within a ~60-day span -> >= 2 each
    assert len(got.transactions) >= 4
    bills = [t for t in got.transactions if t.kind == "bill"]
    deposits = [t for t in got.transactions if t.kind == "deposit"]
    assert len(bills) >= 2 and len(deposits) >= 2
    assert all(t.amount.startswith("-") for t in bills)
    assert all(not t.amount.startswith("-") for t in deposits)
    assert all(start <= t.due_date <= end for t in got.transactions)
    assert len(got.accounts) == 1
    assert got.accounts[0].kind == "bank"
    assert got.accounts[0].current_balance == "500"
    # daily series covers every calendar day of the span, inclusive
    assert len(got.accounts[0].daily) == (end - start).days + 1


async def test_get_forecast_includes_credit_card_without_transactions(
    monkeypatch,
) -> None:
    """A credit card is surfaced (kind='credit') but projects no transactions."""
    today = clock.today()
    seed = today + timedelta(days=15)
    _stub_repo(
        monkeypatch,
        seed_date=seed,
        bank_balance="500",
        credit_accounts=[_account(7, "Amex", "credit")],
    )
    got = await forecast_api.get_forecast(
        start=today, end=today + timedelta(days=30), session=_Session()
    )
    kinds = {a.account_id: a.kind for a in got.accounts}
    assert kinds[7] == "credit"
    # The credit card carries no forecast transactions.
    assert all(t.account_id != 7 for t in got.transactions)


async def test_get_forecast_credit_two_payoff(monkeypatch) -> None:
    """A configured credit card yields two synthetic ``credit_payment`` rows
    that step its daily series DOWN from $0 as a cumulative cash outflow
    (ending at -(payment1 + payment2) = the full amount owed)."""
    from app.models import Account, AccountKind

    # Pin "today" so this test is date-independent. The service derives its own
    # today via clock.today(), so patch it to the same fixed date. On a
    # real calendar day that coincides with payment_due_day (here the 24th), the
    # first credit_payment would land on day 0 and daily[0] would equal that
    # payment instead of $0 — a date-flaky assertion that only failed on those
    # days. Pinning today keeps the first due day strictly inside the span.
    today = date(2026, 8, 20)

    monkeypatch.setattr(clock, "today", lambda: today)

    acc = Account(
        id=7,
        name="Amex",
        kind=AccountKind.CREDIT,
        statement_close_day=26,
        payment_due_day=24,
        statement_balance=Decimal("-1000.00"),
        statement_balance_asof=today,
    )
    _stub_repo(
        monkeypatch,
        seed_date=today + timedelta(days=15),
        bank_balance="500",
        credit_accounts=[acc],
    )

    # Ledger balance as-of last close is -1200 (owed 1200); 400 paid since close
    # and nothing scheduled ahead (``through`` bounds the posted sum, issue #0163).
    async def fake_balance(_s, _account_id, asof=None):
        return Decimal("-1200.00")

    async def fake_credits(_s, _account_id, after, through=None):
        return Decimal("400.00") if through is not None else Decimal("0")

    monkeypatch.setattr(forecast_service.repo, "account_balance", fake_balance)
    monkeypatch.setattr(forecast_service.repo, "sum_credits_after", fake_credits)

    got = await forecast_api.get_forecast(
        start=today, end=today + timedelta(days=120), session=_Session()
    )
    card = next(a for a in got.accounts if a.account_id == 7)
    assert card.kind == "credit"
    # The card line starts at $0 (cumulative cash-outflow view).
    assert card.current_balance == "0.00"
    pays = [t for t in got.transactions if t.account_id == 7]
    assert {t.kind for t in pays} == {"credit_payment"}
    assert len(pays) == 2
    # Payments are cash outflows -> negative steps on the card's series.
    assert sorted(t.amount for t in pays) == ["-200.00", "-800.00"]
    assert all(t.item_id < 0 for t in pays)
    # Payment1 + Payment2 == current_owed -> the card's daily series ends at
    # -(payment1 + payment2) = the full amount owed.
    assert Decimal(card.daily[-1].balance) == Decimal("-1000.00")
    # The card line starts at $0 before the first payment lands.
    assert Decimal(card.daily[0].balance) == Decimal("0")

    # Both payoffs move to today even when their due dates are outside the span.
    immediate = await forecast_api.get_forecast(
        start=today - timedelta(days=1),
        end=today,
        session=_Session(),
        payoffs_today=True,
    )
    new_payoffs = [t for t in immediate.transactions if t.kind == "credit_payment"]
    assert {t.item_id: t.amount for t in new_payoffs} == {
        t.item_id: t.amount for t in pays
    }
    assert all(t.due_date == t.projection_date == today for t in new_payoffs)
    card = next(a for a in immediate.accounts if a.account_id == 7)
    assert [Decimal(p.balance) for p in card.daily] == [Decimal("0"), Decimal("-1000")]

    tomorrow = today + timedelta(days=1)
    later = await forecast_api.get_forecast(
        start=tomorrow, end=tomorrow, session=_Session(), payoffs_today=True
    )
    assert not any(t.kind == "credit_payment" for t in later.transactions)
    card = next(a for a in later.accounts if a.account_id == 7)
    assert Decimal(card.daily[0].balance) == Decimal("-1000")


async def test_get_forecast_credit_non_negative_statement_balance_is_flat(
    monkeypatch,
) -> None:
    """A card with cycle fields but a non-negative (credit) statement balance owes
    nothing, so it keeps the flat path — no payoff rows, no error."""
    from app.models import Account, AccountKind

    today = clock.today()
    acc = Account(
        id=7,
        name="Amex",
        kind=AccountKind.CREDIT,
        statement_close_day=26,
        payment_due_day=24,
        statement_balance=Decimal("250.00"),  # credit balance, nothing owed
        statement_balance_asof=today,
    )
    _stub_repo(
        monkeypatch,
        seed_date=today + timedelta(days=15),
        bank_balance="500",
        credit_accounts=[acc],
    )
    got = await forecast_api.get_forecast(
        start=today, end=today + timedelta(days=60), session=_Session()
    )
    card = next(a for a in got.accounts if a.account_id == 7)
    # Anchored on the ledger-derived balance (as-of today), not statement_balance.
    assert card.current_balance == "500"
    # No synthetic payoff transactions.
    assert all(t.account_id != 7 for t in got.transactions)


async def test_get_forecast_rejects_end_before_start(monkeypatch) -> None:
    _stub_repo(monkeypatch, seed_date=date(2026, 3, 15), bank_balance="500")
    with pytest.raises(HTTPException) as exc:
        await forecast_api.get_forecast(
            start=date(2026, 4, 30), end=date(2026, 3, 1), session=_Session()
        )
    assert exc.value.status_code == 400
