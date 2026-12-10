"""Unit tests for the pure cash-flow forecast projection (100% line coverage).

``app/forecast.py`` is a derivation module (``docs/testing.md`` doctrine): pure,
no ``db``/I/O, unit-tested to 100% and property-tested with ``hypothesis``.
Issue #0036: the projection surfaces overdue pending bills and future-dated
register transactions, and the anchor balance excludes future-dated entries.
"""

from __future__ import annotations

import datetime
from dataclasses import replace
from decimal import Decimal

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from app.cadence import FREQUENCIES
from app.forecast import (
    CREDIT_PAYMENT_KIND,
    Account,
    CcPayoff,
    ForecastResult,
    ProjectedTxn,
    RegisterTxn,
    Series,
    build_forecast,
    cc_payoff,
    cc_payoff_item_id,
    daily_balances,
    last_close,
    next_due_day,
    project_register,
    project_transactions,
)
from app.recurring import next_occurrence

D = datetime.date

_EPOCH = D(2026, 1, 1)


def _series(
    *,
    item_id: int = 1,
    kind: str = "bill",
    amount: str = "100.00",
    frequency: str = "daily",
    seed: datetime.date | None = None,
    account_id: int = 1,
    account_name: str = "Checking",
    remaining_count: int | None = None,
) -> Series:
    return Series(
        item_id=item_id,
        kind=kind,
        amount=Decimal(amount),
        frequency=frequency,
        payee="ACME",
        account_id=account_id,
        account_name=account_name,
        seed_date=seed,
        remaining_count=remaining_count,
    )


def _account(
    account_id: int = 1, name: str = "Checking", balance: str = "0"
) -> Account:
    return Account(account_id=account_id, name=name, current_balance=Decimal(balance))


def _register(
    *,
    entry_id: int = 501,
    account_id: int = 1,
    date: datetime.date,
    amount: str,
    payee: str = "Manual",
    account_name: str = "Checking",
) -> RegisterTxn:
    return RegisterTxn(
        entry_id=entry_id,
        account_id=account_id,
        date=date,
        amount=Decimal(amount),
        payee=payee,
        account_name=account_name,
    )


# ---- project_transactions ----------------------------------------------------


def test_seed_none_projects_nothing() -> None:
    s = _series(seed=None)
    assert (
        project_transactions(s, D(2026, 1, 10), D(2026, 2, 10), today=datetime.date.min)
        == []
    )


def test_seed_in_future_within_span_projects_single() -> None:
    s = _series(frequency="once", seed=D(2026, 1, 15))
    got = project_transactions(
        s, D(2026, 1, 1), D(2026, 1, 31), today=datetime.date.min
    )
    assert len(got) == 1
    t = got[0]
    assert t.due_date == D(2026, 1, 15)
    assert t.amount == Decimal("-100.00")  # bill -> negative
    assert t.kind == "bill"
    assert t.payee == "ACME"
    assert t.account_id == 1


def test_deposit_sign_is_positive() -> None:
    s = _series(kind="deposit", amount="250.00", frequency="once", seed=D(2026, 1, 15))
    got = project_transactions(
        s, D(2026, 1, 1), D(2026, 1, 31), today=datetime.date.min
    )
    assert got[0].amount == Decimal("250.00")


def test_seed_in_future_daily_projects_forward() -> None:
    # a non-overdue seed lands at the seed date and steps forward.
    s = _series(frequency="daily", seed=D(2026, 1, 7))
    got = project_transactions(
        s, D(2026, 1, 1), D(2026, 1, 12), today=datetime.date.min
    )
    assert [t.due_date for t in got] == [
        D(2026, 1, 7),
        D(2026, 1, 8),
        D(2026, 1, 9),
        D(2026, 1, 10),
        D(2026, 1, 11),
        D(2026, 1, 12),
    ]


def test_overdue_pending_bill_is_surfaced_not_elided() -> None:
    # Issue #0036 (1): a pending occurrence already past due is NOT silently
    # advanced past today — it appears at its due date and steps forward.
    s = _series(frequency="daily", seed=D(2026, 1, 5))
    got = project_transactions(s, D(2026, 1, 1), D(2026, 1, 8), today=datetime.date.min)
    assert [t.due_date for t in got] == [
        D(2026, 1, 5),
        D(2026, 1, 6),
        D(2026, 1, 7),
        D(2026, 1, 8),
    ]
    assert all(t.amount == Decimal("-100.00") for t in got)


def test_overdue_monthly_seed_surfaced_and_continues() -> None:
    # A monthly bill whose pending occurrence (Jan-5) is past due is surfaced at
    # its due date and the series keeps stepping (Feb-5, Mar-5...).
    s = _series(frequency="monthly", seed=D(2026, 1, 5), amount="50")
    got = project_transactions(
        s, D(2026, 1, 1), D(2026, 3, 31), today=datetime.date.min
    )
    assert [t.due_date for t in got] == [D(2026, 1, 5), D(2026, 2, 5), D(2026, 3, 5)]
    assert all(t.amount == Decimal("-50") for t in got)


def test_overdue_occurrences_land_today_with_original_identity() -> None:
    today = D(2026, 3, 10)
    bill = _series(
        frequency="monthly", seed=D(2025, 12, 5), amount="50", remaining_count=4
    )
    deposit = _series(
        item_id=2, kind="deposit", frequency="once", seed=D(2025, 12, 20), amount="125"
    )
    for start in (today, D(2026, 1, 1)):
        result = build_forecast(
            [bill, deposit],
            [],
            [_account(balance="1000")],
            start,
            D(2026, 3, 31),
            today=today,
        )
        assert len(result.transactions) == 5
        assert [t.due_date for t in result.transactions] == [
            D(2025, 12, 5),
            D(2025, 12, 20),
            D(2026, 1, 5),
            D(2026, 2, 5),
            D(2026, 3, 5),
        ]
        assert all(t.projection_date == today for t in result.transactions)
        assert all(
            p.balance == Decimal("1000")
            for p in result.accounts[0].daily
            if p.date < today
        )
        assert all(
            p.balance == Decimal("925")
            for p in result.accounts[0].daily
            if p.date >= today
        )
    assert project_transactions(bill, D(2026, 1, 1), D(2026, 3, 9), today=today) == []
    assert project_transactions(bill, D(2026, 3, 11), D(2026, 3, 31), today=today) == []


def test_profile_stops_when_cadence_returns_none_after_emit() -> None:
    # one-time series emits once, then next_occurrence is None and the loop ends.
    s = _series(frequency="once", seed=D(2026, 1, 15))
    got = project_transactions(
        s, D(2026, 1, 1), D(2026, 1, 31), today=datetime.date.min
    )
    assert len(got) == 1


def test_deposit_kind_and_amount_propagate() -> None:
    s = _series(kind="deposit", amount="12.34", frequency="daily", seed=D(2026, 2, 1))
    got = project_transactions(s, D(2026, 2, 1), D(2026, 2, 2), today=datetime.date.min)
    assert [t.amount for t in got] == [Decimal("12.34"), Decimal("12.34")]


def test_seed_after_span_end_projects_nothing() -> None:
    s = _series(frequency="daily", seed=D(2026, 3, 1))
    assert (
        project_transactions(s, D(2026, 1, 1), D(2026, 2, 1), today=datetime.date.min)
        == []
    )


# ---- project_register --------------------------------------------------------


def test_register_future_entry_projected_as_discrete_txn() -> None:
    # Issue #0036 (2): a future-dated register transaction is a discrete row.
    r = _register(date=D(2026, 3, 10), amount="-250.00")
    got = project_register([r], D(2026, 3, 1), D(2026, 3, 31))
    assert len(got) == 1
    t = got[0]
    assert t.due_date == D(2026, 3, 10)
    assert t.amount == Decimal("-250.00")
    assert t.kind == "bill"
    assert t.item_id == -501  # negated ledger entry id, distinct from series ids
    assert t.payee == "Manual"
    assert t.account_id == 1
    assert t.account_name == "Checking"


def test_register_positive_is_deposit() -> None:
    r = _register(date=D(2026, 3, 10), amount="500.00")
    got = project_register([r], D(2026, 3, 1), D(2026, 3, 31))
    assert got[0].amount == Decimal("500.00")
    assert got[0].kind == "deposit"


def test_register_outside_span_is_skipped() -> None:
    before = _register(date=D(2026, 2, 28), amount="-1")
    after = _register(date=D(2026, 4, 2), amount="-1")
    inside = _register(date=D(2026, 3, 15), amount="-1")
    got = project_register([before, inside, after], D(2026, 3, 1), D(2026, 3, 31))
    assert [t.due_date for t in got] == [D(2026, 3, 15)]


# ---- daily_balances ----------------------------------------------------------


def test_daily_balances_flat_before_first_occurrence() -> None:
    txns = [
        ProjectedTxn(
            item_id=1,
            kind="bill",
            due_date=D(2026, 1, 5),
            amount=Decimal("-10"),
            payee="ACME",
            account_id=1,
            account_name="Checking",
            projection_date=D(2026, 1, 5),
        )
    ]
    got = daily_balances(_account(balance="100"), txns, D(2026, 1, 1), D(2026, 1, 4))
    assert [p.balance for p in got] == [
        Decimal("100"),
        Decimal("100"),
        Decimal("100"),
        Decimal("100"),
    ]
    assert got[0].date == D(2026, 1, 1)


def test_daily_balances_cumulates_and_covers_whole_span() -> None:
    txns = [
        ProjectedTxn(
            item_id=2,
            kind="deposit",
            due_date=D(2026, 1, 3),
            amount=Decimal("25"),
            payee="D",
            account_id=1,
            account_name="Checking",
            projection_date=D(2026, 1, 3),
        ),
        ProjectedTxn(
            item_id=1,
            kind="bill",
            due_date=D(2026, 1, 3),
            amount=Decimal("-5"),
            payee="B",
            account_id=1,
            account_name="Checking",
            projection_date=D(2026, 1, 3),
        ),
        ProjectedTxn(
            item_id=3,
            kind="bill",
            due_date=D(2026, 1, 4),
            amount=Decimal("-1"),
            payee="C",
            account_id=1,
            account_name="Checking",
            projection_date=D(2026, 1, 4),
        ),
    ]
    got = daily_balances(_account(balance="100"), txns, D(2026, 1, 2), D(2026, 1, 5))
    # day2: 100; day3: 100 + 25 - 5 = 120; day4: 120 - 1 = 119; day5: 119
    assert [(p.date, p.balance) for p in got] == [
        (D(2026, 1, 2), Decimal("100")),
        (D(2026, 1, 3), Decimal("120")),
        (D(2026, 1, 4), Decimal("119")),
        (D(2026, 1, 5), Decimal("119")),
    ]


def test_daily_balances_ignores_other_accounts() -> None:
    other = ProjectedTxn(
        item_id=9,
        kind="bill",
        due_date=D(2026, 1, 3),
        amount=Decimal("-50"),
        payee="Other",
        account_id=2,
        account_name="Savings",
        projection_date=D(2026, 1, 3),
    )
    mine = ProjectedTxn(
        item_id=1,
        kind="bill",
        due_date=D(2026, 1, 3),
        amount=Decimal("-10"),
        payee="ACME",
        account_id=1,
        account_name="Checking",
        projection_date=D(2026, 1, 3),
    )
    got = daily_balances(
        _account(balance="0"), [other, mine], D(2026, 1, 3), D(2026, 1, 3)
    )
    assert got[0].balance == Decimal("-60")


# ---- build_forecast ----------------------------------------------------------


def test_build_forecast_sorts_and_per_account_daily() -> None:
    series_list = [
        _series(
            item_id=2,
            seed=D(2026, 1, 5),
            amount="10",
            account_id=2,
            account_name="Savings",
        ),
        _series(
            item_id=1,
            seed=D(2026, 1, 5),
            amount="20",
            account_id=1,
            account_name="Checking",
        ),
    ]
    accounts = [_account(1, "Checking", "100"), _account(2, "Savings", "50")]
    res = build_forecast(
        series_list, [], accounts, D(2026, 1, 5), D(2026, 1, 5), today=datetime.date.min
    )
    assert res.span_start == D(2026, 1, 5)
    assert res.span_end == D(2026, 1, 5)
    assert [t.item_id for t in res.transactions] == [1, 2]  # sorted by (date, id)
    assert [a.account_id for a in res.accounts] == [1, 2]
    assert res.accounts[0].current_balance == Decimal("100")
    assert len(res.accounts[0].daily) == 1
    assert res.accounts[0].daily[0].balance == Decimal("80")  # 100 - 20
    assert res.accounts[1].daily[0].balance == Decimal("40")  # 50 - 10


def test_build_forecast_folds_register_txns_into_account_daily() -> None:
    # A future-dated register entry lands on its date and steps that account's
    # daily balance exactly like a recurring occurrence (issue #0036 consistency).
    series_list = [
        _series(item_id=1, frequency="once", seed=D(2026, 3, 5), amount="20")
    ]
    register = [_register(date=D(2026, 3, 7), amount="-250.00")]
    accounts = [_account(1, "Checking", "100")]
    res = build_forecast(
        series_list,
        register,
        accounts,
        D(2026, 3, 5),
        D(2026, 3, 7),
        today=datetime.date.min,
    )
    dates = {t.due_date for t in res.transactions}
    assert dates == {D(2026, 3, 5), D(2026, 3, 7)}
    balances = {p.date: p.balance for p in res.accounts[0].daily}
    assert balances[D(2026, 3, 5)] == Decimal("80")  # 100 - 20
    assert balances[D(2026, 3, 6)] == Decimal("80")
    assert balances[D(2026, 3, 7)] == Decimal("-170")  # 80 - 250


def test_build_forecast_empty_inputs() -> None:
    res = build_forecast(
        [], [], [], D(2026, 1, 1), D(2026, 1, 10), today=datetime.date.min
    )
    assert isinstance(res, ForecastResult)
    assert res.transactions == []
    assert res.accounts == []


def test_build_forecast_series_name_fields() -> None:
    s = _series(item_id=7, seed=D(2026, 2, 2), account_name="Savings")
    res = build_forecast(
        [s],
        [],
        [_account(1, "Savings", "0")],
        D(2026, 2, 1),
        D(2026, 2, 3),
        today=datetime.date.min,
    )
    assert res.transactions[0].account_name == "Savings"
    assert res.accounts[0].account_name == "Savings"


def test_build_forecast_credit_account_is_flat_and_tagged() -> None:
    """A credit card (kind='credit') carries no transactions, so its daily series
    is flat at the current balance and the kind propagates to the series."""
    accounts = [
        Account(
            account_id=3,
            name="Amex",
            current_balance=Decimal("-450"),
            kind="credit",
        ),
        _account(1, "Checking", "100"),
    ]
    series_list = [_series(item_id=1, seed=D(2026, 2, 2), amount="20")]
    res = build_forecast(
        series_list, [], accounts, D(2026, 2, 1), D(2026, 2, 3), today=datetime.date.min
    )
    kinds = {a.account_id: a.kind for a in res.accounts}
    assert kinds[3] == "credit"
    assert kinds[1] == "bank"
    credit = next(a for a in res.accounts if a.account_id == 3)
    assert [p.balance for p in credit.daily] == [
        Decimal("-450"),
        Decimal("-450"),
        Decimal("-450"),
    ]


# ---- cc_payoff (credit-card two statement payments) ---------------------------


def test_last_close_same_month() -> None:
    # 26 <= 27 so the close is this month, not last.
    assert last_close(D(2026, 8, 27), 26) == D(2026, 8, 26)


def test_last_close_previous_month() -> None:
    # 26 > 20, so the most-recent close is last month's.
    assert last_close(D(2026, 8, 20), 26) == D(2026, 7, 26)


def test_last_close_january_rollover() -> None:
    # 26 > 10 in January rolls back to December of the prior year.
    assert last_close(D(2026, 1, 10), 26) == D(2025, 12, 26)


def test_next_due_day_same_month() -> None:
    assert next_due_day(D(2026, 2, 10), 24) == D(2026, 2, 24)


def test_next_due_day_today_is_due() -> None:
    assert next_due_day(D(2026, 2, 24), 24) == D(2026, 2, 24)


def test_next_due_day_next_month() -> None:
    assert next_due_day(D(2026, 2, 26), 24) == D(2026, 3, 24)


def test_last_close_month_end_clamps_short_months() -> None:
    # A month-end card (close_day=31) closes on the actual last day of each
    # month: Feb 28, Mar 31, Apr 30 (+1 month steps).
    assert last_close(D(2026, 3, 15), 31) == D(2026, 2, 28)  # Feb has no 31st
    assert last_close(D(2026, 4, 15), 31) == D(2026, 3, 31)
    assert last_close(D(2026, 5, 15), 31) == D(2026, 4, 30)
    # On/after the month's last day, the close is this month's last day.
    assert last_close(D(2026, 4, 30), 31) == D(2026, 4, 30)


def test_last_close_30_stays_exact_in_31_day_month() -> None:
    # close_day=30 is exact in a 31-day month -> Mar 30, not the month-end 31st.
    assert last_close(D(2026, 4, 15), 30) == D(2026, 3, 30)


def test_next_due_day_month_end_clamps_short_months() -> None:
    # A month-end due day (31) lands on the last day of each month.
    assert next_due_day(D(2026, 4, 1), 31) == D(2026, 4, 30)
    assert next_due_day(D(2026, 4, 30), 31) == D(2026, 4, 30)
    assert next_due_day(D(2026, 5, 1), 31) == D(2026, 5, 31)


def test_cc_payoff_month_end_cycle() -> None:
    # Apple-style card: statement closes on the last day of the month (31) and
    # payment is due on the last day of the following month (31). Two due dates
    # are consecutive month-ends.
    plan = cc_payoff(
        close_day=31,
        due_day=31,
        current_owed=Decimal("1000.00"),
        owed_at_last_close=Decimal("1200.00"),
        paid_since_close=Decimal("400.00"),
        today=D(2026, 5, 10),
    )
    assert plan.last_close == D(2026, 4, 30)  # last day of April
    assert plan.payment1_due == D(2026, 5, 31)  # last day of May
    assert plan.payment2_due == D(2026, 6, 30)  # last day of June
    assert plan.payment1 == Decimal("800.00")
    assert plan.payment2 == Decimal("200.00")
    assert plan.payment1 + plan.payment2 == Decimal("1000.00")


def test_cc_payoff_reconciles_two_payments() -> None:
    plan = cc_payoff(
        close_day=26,
        due_day=24,
        current_owed=Decimal("1000.00"),
        owed_at_last_close=Decimal("1200.00"),
        paid_since_close=Decimal("400.00"),
        today=D(2026, 2, 10),
    )
    assert isinstance(plan, CcPayoff)
    # last_close = 2026-01-26; two next due days = 2026-02-24, 2026-03-24.
    assert plan.last_close == D(2026, 1, 26)
    assert plan.payment1_due == D(2026, 2, 24)
    assert plan.payment2_due == D(2026, 3, 24)
    # Payment1 = 1200 - 400 = 800 (still-unpaid current bill); Payment2 = rest.
    assert plan.payment1 == Decimal("800.00")
    assert plan.payment2 == Decimal("200.00")
    assert plan.payment1 + plan.payment2 == Decimal("1000.00")


def test_cc_payoff_fully_prepaid_current_bill() -> None:
    # Paid MORE than was owed at last close -> Payment1 = 0 (nothing due now).
    plan = cc_payoff(
        close_day=26,
        due_day=24,
        current_owed=Decimal("500.00"),
        owed_at_last_close=Decimal("500.00"),
        paid_since_close=Decimal("700.00"),
        today=D(2026, 2, 10),
    )
    assert plan.payment1 == Decimal("0")
    assert plan.payment2 == Decimal("500.00")
    assert plan.payment1 + plan.payment2 == Decimal("500.00")


def test_cc_payoff_clamps_payment1_to_current_owed() -> None:
    # Pathological case: the ledger-derived bill portion exceeds the bank's
    # authoritative owed; Payment1 clamps so the two still sum exactly.
    plan = cc_payoff(
        close_day=26,
        due_day=24,
        current_owed=Decimal("100.00"),
        owed_at_last_close=Decimal("1000.00"),
        paid_since_close=Decimal("300.00"),
        today=D(2026, 2, 10),
    )
    assert plan.payment1 == Decimal("100.00")
    assert plan.payment2 == Decimal("0")
    assert plan.payment1 + plan.payment2 == Decimal("100.00")


def test_cc_payoff_close_near_month_end() -> None:
    # today after close-day-26 in the same month: last_close is this month.
    plan = cc_payoff(
        close_day=26,
        due_day=24,
        current_owed=Decimal("90.00"),
        owed_at_last_close=Decimal("90.00"),
        paid_since_close=Decimal("0"),
        today=D(2026, 2, 27),
    )
    assert plan.last_close == D(2026, 2, 26)
    assert plan.payment1 == Decimal("90.00")
    assert plan.payment2 == Decimal("0")


def test_cc_payoff_scheduled_payment_clears_the_whole_projection() -> None:
    # Issue #0163: the user entered a future-dated transfer that pays the card
    # off. The bank leg of that move is projected on its own account line, so the
    # card must project NO synthetic payment — otherwise the same $496.46 is
    # drawn twice (once as the bank drawdown, once as the card's payoff dip).
    plan = cc_payoff(
        close_day=31,
        due_day=31,
        current_owed=Decimal("496.46"),
        owed_at_last_close=Decimal("858.54"),
        paid_since_close=Decimal("800.00"),
        today=D(2026, 8, 29),
        scheduled_payments=Decimal("496.46"),
    )
    assert plan.payment1 == Decimal("0")
    assert plan.payment2 == Decimal("0")


def test_cc_payoff_partial_scheduled_payment_leaves_the_remainder() -> None:
    # A scheduled payment smaller than the balance only nets out its own amount;
    # the two payments still sum to what is left to model.
    plan = cc_payoff(
        close_day=26,
        due_day=24,
        current_owed=Decimal("1000.00"),
        owed_at_last_close=Decimal("1200.00"),
        paid_since_close=Decimal("400.00"),
        today=D(2026, 2, 10),
        scheduled_payments=Decimal("300.00"),
    )
    assert plan.payment1 == Decimal("500.00")
    assert plan.payment2 == Decimal("200.00")
    assert plan.payment1 + plan.payment2 == Decimal("700.00")


@pytest.mark.parametrize(
    ("scheduled", "first", "second"),
    [
        ("300.00", "400.00", "600.00"),
        ("700.00", "0.00", "600.00"),
        ("900.00", "0.00", "400.00"),
    ],
)
def test_cc_payoff_scheduled_payments_settle_current_statement_first(
    scheduled: str, first: str, second: str
) -> None:
    plan = cc_payoff(
        close_day=26,
        due_day=24,
        current_owed=Decimal("1300.00"),
        owed_at_last_close=Decimal("800.00"),
        paid_since_close=Decimal("100.00"),
        today=D(2026, 2, 10),
        scheduled_payments=Decimal(scheduled),
    )
    assert (plan.payment1, plan.payment1_due) == (Decimal(first), D(2026, 2, 24))
    assert (plan.payment2, plan.payment2_due) == (Decimal(second), D(2026, 3, 24))


def test_cc_payoff_overscheduled_payment_never_goes_negative() -> None:
    # Scheduling MORE than is owed leaves nothing to model, not a credit.
    plan = cc_payoff(
        close_day=26,
        due_day=24,
        current_owed=Decimal("100.00"),
        owed_at_last_close=Decimal("100.00"),
        paid_since_close=Decimal("0"),
        today=D(2026, 2, 10),
        scheduled_payments=Decimal("250.00"),
    )
    assert plan.payment1 == Decimal("0")
    assert plan.payment2 == Decimal("0")


def test_cc_payoff_item_id_is_reserved_and_distinct() -> None:
    ids = {
        cc_payoff_item_id(1, 1),
        cc_payoff_item_id(1, 2),
        cc_payoff_item_id(2, 1),
    }
    assert len(ids) == 3
    assert all(i < 0 for i in ids)
    # Far outside any recurring series id (>= 1) and register ids (-small).
    assert all(i < -100_000_000 for i in ids)


def test_build_forecast_credit_two_payoff() -> None:
    """A configured credit card gets a two-payoff daily series anchored on its
    statement balance that steps Payment1 at due1 and Payment2 at due2 to 0."""
    acc = Account(
        account_id=3, name="Amex", current_balance=Decimal("-1000.00"), kind="credit"
    )
    payoffs = [
        ProjectedTxn(
            item_id=cc_payoff_item_id(3, 1),
            kind=CREDIT_PAYMENT_KIND,
            due_date=D(2026, 2, 24),
            amount=Decimal("800.00"),
            payee="Card payment",
            account_id=3,
            account_name="Amex",
            projection_date=D(2026, 2, 24),
        ),
        ProjectedTxn(
            item_id=cc_payoff_item_id(3, 2),
            kind=CREDIT_PAYMENT_KIND,
            due_date=D(2026, 3, 24),
            amount=Decimal("200.00"),
            payee="Card payment",
            account_id=3,
            account_name="Amex",
            projection_date=D(2026, 3, 24),
        ),
    ]
    res = build_forecast(
        [], [], [acc], D(2026, 2, 1), D(2026, 3, 24), payoffs, today=datetime.date.min
    )
    kinds = {t.kind for t in res.transactions}
    assert kinds == {CREDIT_PAYMENT_KIND}
    series = [a for a in res.accounts if a.account_id == 3][0]
    assert series.current_balance == Decimal("-1000.00")
    bal = {p.date: p.balance for p in series.daily}
    assert bal[D(2026, 2, 23)] == Decimal("-1000.00")
    assert bal[D(2026, 2, 24)] == Decimal("-200.00")  # -1000 + 800
    assert bal[D(2026, 3, 23)] == Decimal("-200.00")
    assert bal[D(2026, 3, 24)] == Decimal("0.00")  # -200 + 200 -> exactly 0


def test_build_forecast_payoff_outside_span_is_excluded() -> None:
    """Payoff payments due outside [start, end] are not projected (matching the
    register rule), so a narrow span never shows an out-of-span grid row."""
    acc = Account(
        account_id=3, name="Amex", current_balance=Decimal("-1000.00"), kind="credit"
    )
    in_span = ProjectedTxn(
        item_id=cc_payoff_item_id(3, 1),
        kind=CREDIT_PAYMENT_KIND,
        due_date=D(2026, 2, 24),
        amount=Decimal("1000.00"),
        payee="Card payment",
        account_id=3,
        account_name="Amex",
        projection_date=D(2026, 2, 24),
    )
    out_of_span = ProjectedTxn(
        item_id=cc_payoff_item_id(3, 2),
        kind=CREDIT_PAYMENT_KIND,
        due_date=D(2026, 3, 24),
        amount=Decimal("0.00"),
        payee="Card payment",
        account_id=3,
        account_name="Amex",
        projection_date=D(2026, 3, 24),
    )
    # Span == a single day that only contains Payment1's due date.
    res = build_forecast(
        [],
        [],
        [acc],
        D(2026, 2, 24),
        D(2026, 2, 24),
        [in_span, out_of_span],
        today=datetime.date.min,
    )
    card_txns = [t for t in res.transactions if t.account_id == 3]
    assert [t.item_id for t in card_txns] == [in_span.item_id]
    series = [a for a in res.accounts if a.account_id == 3][0]
    assert series.daily[-1].balance == Decimal("0.00")  # -1000 + 1000 (in-span step)


@given(
    st.integers(min_value=1, max_value=28),  # close_day
    st.integers(min_value=1, max_value=28),  # due_day
    st.decimals(min_value=0, max_value=10000, places=2),  # current_owed
    st.decimals(min_value=0, max_value=10000, places=2),  # owed_at_last_close
    st.decimals(min_value=0, max_value=10000, places=2),  # paid_since_close
    st.decimals(min_value=0, max_value=10000, places=2),  # scheduled_payments
)
def test_cc_payoff_identity_holds_for_any_inputs(
    close_day,
    due_day,
    current_owed,
    owed_at_last_close,
    paid_since_close,
    scheduled_payments,
) -> None:
    """For any valid day-of-month / non-negative money inputs, the two reconciled
    payments are non-negative and always sum exactly to the amount still to model
    — ``current_owed`` less whatever the user has already scheduled, floored at
    zero (issue #0163)."""
    plan = cc_payoff(
        close_day=close_day,
        due_day=due_day,
        current_owed=Decimal(str(current_owed)),
        owed_at_last_close=Decimal(str(owed_at_last_close)),
        paid_since_close=Decimal(str(paid_since_close)),
        today=D(2026, 8, 21),
        scheduled_payments=Decimal(str(scheduled_payments)),
    )
    remaining = max(
        Decimal("0"), Decimal(str(current_owed)) - Decimal(str(scheduled_payments))
    )
    assert plan.payment1 >= 0
    assert plan.payment2 >= 0
    assert plan.payment1 + plan.payment2 == remaining
    if paid_since_close + scheduled_payments >= owed_at_last_close:
        assert plan.payment1 == 0
    # due2 always follows due1, both at/after today.
    assert plan.payment1_due >= D(2026, 8, 21)
    assert plan.payment2_due > plan.payment1_due


def test_finite_series_stops_after_remaining_count() -> None:
    """A loan with three payments left projects three, not one a month (#0324)."""
    s = _series(frequency="monthly", seed=D(2026, 1, 15), remaining_count=3)
    got = project_transactions(
        s, D(2026, 1, 1), D(2026, 12, 31), today=datetime.date.min
    )
    assert [t.due_date for t in got] == [D(2026, 1, 15), D(2026, 2, 15), D(2026, 3, 15)]


def test_finite_series_count_runs_from_the_seed_not_the_span() -> None:
    # Occurrences before the span still consume the count.
    s = _series(frequency="monthly", seed=D(2026, 1, 15), remaining_count=3)
    got = project_transactions(
        s, D(2026, 3, 1), D(2026, 12, 31), today=datetime.date.min
    )
    assert [t.due_date for t in got] == [D(2026, 3, 15)]


# ---- hypothesis property tests -----------------------------------------------


@given(
    st.integers(min_value=0, max_value=200),  # seed offset from epoch
    st.integers(min_value=0, max_value=200),  # today offset from epoch
    st.integers(min_value=0, max_value=60),  # days before span start
    st.integers(min_value=0, max_value=40),  # span length
)
def test_project_daily_emits_exactly_seed_cadence_in_span(
    seed_off: int, today_off: int, before: int, span_len: int
) -> None:
    """Every pending daily occurrence is included by projection date."""
    seed = _EPOCH + datetime.timedelta(days=seed_off)
    today = _EPOCH + datetime.timedelta(days=today_off)
    start = today + datetime.timedelta(days=before)
    end = start + datetime.timedelta(days=span_len)
    s = _series(frequency="daily", seed=seed)
    got = project_transactions(s, start, end, today=today)
    expected = [
        seed + datetime.timedelta(days=i)
        for i in range(max(0, (end - seed).days + 1))
        if start <= max(seed + datetime.timedelta(days=i), today) <= end
    ]
    assert [t.due_date for t in got] == expected
    assert [t.projection_date for t in got] == [max(d, today) for d in expected]


@given(
    st.integers(min_value=0, max_value=200),  # seed offset
    st.integers(min_value=0, max_value=200),  # reg offset (future entry)
    st.integers(min_value=0, max_value=40),  # span length
)
def test_daily_series_consistency_with_overdue_and_register(
    seed_off: int, reg_off: int, span_len: int
) -> None:
    """The daily series covers every day of the span and each account's last
    balance equals its anchor balance plus the sum of its own projected
    transactions (recurring + register)."""
    seed = _EPOCH + datetime.timedelta(days=seed_off)
    reg_date = _EPOCH + datetime.timedelta(days=reg_off)
    start = _EPOCH
    end = start + datetime.timedelta(days=span_len)
    s = _series(item_id=1, kind="bill", amount="5", frequency="daily", seed=seed)
    register = [_register(entry_id=900, account_id=1, date=reg_date, amount="-8.00")]
    accounts = [_account(1, "Checking", "100")]
    res = build_forecast([s], register, accounts, start, end, today=datetime.date.min)
    a = res.accounts[0]
    assert len(a.daily) == (end - start).days + 1
    assert a.daily[0].date == start and a.daily[-1].date == end
    mine = [t for t in res.transactions if t.account_id == a.account_id]
    assert a.daily[-1].balance == a.current_balance + Decimal(
        sum(t.amount for t in mine)
    )


@settings(max_examples=50)
@given(
    st.sampled_from(["monthly", "weekly", "bimonthly", "quarterly", "yearly"]),
    st.integers(min_value=0, max_value=90),  # seed offset
    st.integers(min_value=0, max_value=720),  # span length in days
)
def test_daily_series_length_for_multiple_cadences(
    freq: str, seed_off: int, span_len: int
) -> None:
    """For any cadence, the per-account daily series covers every day of the span
    and each account's last balance equals its anchor plus the sum of its own
    projected transactions."""
    seed = _EPOCH + datetime.timedelta(days=seed_off)
    start = _EPOCH
    end = start + datetime.timedelta(days=span_len)
    s_a = _series(
        item_id=1,
        kind="bill",
        amount="5",
        frequency=freq,
        seed=seed,
        account_id=1,
        account_name="Checking",
    )
    accounts = [_account(1, "Checking", "100")]
    res = build_forecast([s_a], [], accounts, start, end, today=datetime.date.min)
    a = res.accounts[0]
    assert len(a.daily) == (end - start).days + 1
    mine = [t for t in res.transactions if t.account_id == a.account_id]
    assert a.daily[-1].balance == a.current_balance + Decimal(
        sum(t.amount for t in mine)
    )


@settings(max_examples=50)
@given(
    st.sampled_from(["daily", "weekly", "monthly", "quarterly", "yearly", "once"]),
    st.integers(min_value=0, max_value=90),  # seed offset
    st.integers(min_value=0, max_value=60),  # span start offset
    st.integers(min_value=0, max_value=720),  # span length in days
    st.one_of(st.none(), st.integers(min_value=1, max_value=12)),
)
def test_remaining_count_bounds_the_projection(
    freq: str, seed_off: int, start_off: int, span_len: int, count: int | None
) -> None:
    """A series with count *n* projects at most *n* occurrences on any span, and
    exactly the open-ended projection's first ones; ``None`` is unchanged (#0324)."""
    seed = _EPOCH + datetime.timedelta(days=seed_off)
    start = _EPOCH + datetime.timedelta(days=start_off)
    end = start + datetime.timedelta(days=span_len)
    open_ended = project_transactions(
        _series(frequency=freq, seed=seed), start, end, today=datetime.date.min
    )
    finite = project_transactions(
        _series(frequency=freq, seed=seed, remaining_count=count),
        start,
        end,
        today=datetime.date.min,
    )
    if count is None:
        assert finite == open_ended
        return
    assert len(finite) <= count
    assert finite == open_ended[: len(finite)]


# ---- per-occurrence overrides (#0318) -----------------------------------------


def _uniform_projection(
    series: Series, start: datetime.date, end: datetime.date
) -> list[ProjectedTxn]:
    """Uniform amounts on an anchored calendar chain (#0318, #0362)."""
    if series.seed_date is None:
        return []
    amount = -series.amount if series.kind == "bill" else series.amount
    due: datetime.date | None = series.seed_date
    out: list[ProjectedTxn] = []
    while due is not None and due <= end:
        if due >= start:
            out.append(
                ProjectedTxn(
                    item_id=series.item_id,
                    kind=series.kind,
                    due_date=due,
                    amount=amount,
                    payee=series.payee,
                    account_id=series.account_id,
                    account_name=series.account_name,
                    projection_date=due,
                )
            )
        due = next_occurrence(
            due, series.frequency, series.anchor_day or series.seed_date.day
        )
    return out


def test_override_projects_that_occurrence_at_its_own_amount() -> None:
    base = _series(frequency="monthly", seed=D(2026, 1, 15), amount="120.00")
    series = replace(base, overrides={D(2026, 3, 15): Decimal("180")})
    txns = project_transactions(
        series, D(2026, 1, 1), D(2026, 4, 30), today=datetime.date.min
    )
    assert [(t.due_date, t.amount) for t in txns] == [
        (D(2026, 1, 15), Decimal("-120.00")),
        (D(2026, 2, 15), Decimal("-120.00")),
        (D(2026, 3, 15), Decimal("-180")),
        (D(2026, 4, 15), Decimal("-120.00")),
    ]


_series_inputs = st.fixed_dictionaries(
    {
        "kind": st.sampled_from(["bill", "deposit"]),
        "frequency": st.sampled_from(sorted(FREQUENCIES)),
        "seed_offset": st.integers(min_value=-40, max_value=200),
        "amount": st.decimals(
            min_value=Decimal("0.01"), max_value=Decimal("99999"), places=2
        ),
        "span": st.integers(min_value=0, max_value=500),
    }
)


def _from(inputs: dict, overrides: dict | None = None) -> Series:
    return Series(
        item_id=7,
        kind=inputs["kind"],
        amount=inputs["amount"],
        frequency=inputs["frequency"],
        payee="ACME",
        account_id=1,
        account_name="Checking",
        seed_date=_EPOCH + datetime.timedelta(days=inputs["seed_offset"]),
        overrides=overrides or {},
    )


@settings(max_examples=200)
@given(inputs=_series_inputs)
@example(
    inputs={
        "kind": "bill",
        "frequency": "monthly",
        "seed_offset": -1,
        "amount": Decimal("0.01"),
        "span": 86,
    }
)
def test_no_overrides_projects_uniform_amounts_on_the_anchored_chain(
    inputs: dict,
) -> None:
    end = _EPOCH + datetime.timedelta(days=inputs["span"])
    series = _from(inputs)
    assert project_transactions(
        series, _EPOCH, end, today=datetime.date.min
    ) == _uniform_projection(series, _EPOCH, end)


@settings(max_examples=200)
@given(
    inputs=_series_inputs,
    pick=st.integers(min_value=0, max_value=10_000),
    override=st.decimals(
        min_value=Decimal("0.01"), max_value=Decimal("99999"), places=2
    ),
)
def test_an_override_changes_exactly_one_projected_occurrence(
    inputs: dict, pick: int, override: Decimal
) -> None:
    end = _EPOCH + datetime.timedelta(days=inputs["span"])
    before = project_transactions(_from(inputs), _EPOCH, end, today=datetime.date.min)
    if not before:
        return
    target = before[pick % len(before)].due_date
    after = project_transactions(
        _from(inputs, {target: override}), _EPOCH, end, today=datetime.date.min
    )
    assert [t.due_date for t in after] == [t.due_date for t in before]
    changed = [(b, a) for b, a in zip(before, after, strict=True) if b != a]
    signed = -override if inputs["kind"] == "bill" else override
    if override == inputs["amount"]:
        assert changed == []
    else:
        assert len(changed) == 1
        assert changed[0][1].due_date == target
        assert changed[0][1].amount == signed


@given(inputs=_series_inputs, offset=st.integers(min_value=-60, max_value=600))
def test_an_override_off_the_schedule_changes_nothing(
    inputs: dict, offset: int
) -> None:
    end = _EPOCH + datetime.timedelta(days=inputs["span"])
    before = project_transactions(_from(inputs), _EPOCH, end, today=datetime.date.min)
    stray = _EPOCH + datetime.timedelta(days=offset)
    if stray in {t.due_date for t in before}:
        return
    after = project_transactions(
        _from(inputs, {stray: Decimal("1.23")}), _EPOCH, end, today=datetime.date.min
    )
    assert after == before


@given(st.integers(min_value=1, max_value=10000000))
def test_recurring_transfer_conserves_money_and_clamps_both_legs(cents: int) -> None:
    today = D(2026, 3, 15)
    series = replace(
        _series(
            frequency="monthly", seed=D(2026, 1, 31), amount="100", remaining_count=4
        ),
        to_account_id=2,
        to_account_name="Savings",
        anchor_day=31,
        overrides={D(2026, 2, 28): Decimal(cents) / 100},
    )
    result = build_forecast(
        [series],
        [],
        [_account(balance="1000"), _account(2, "Savings", "500")],
        D(2026, 1, 1),
        D(2026, 4, 30),
        today=today,
    )
    assert len(result.transactions) == 8
    for due in (D(2026, 1, 31), D(2026, 2, 28), D(2026, 3, 31), D(2026, 4, 30)):
        legs = [t for t in result.transactions if t.due_date == due]
        assert [t.account_id for t in legs] == [1, 2]
        assert legs[0].amount == -legs[1].amount
        assert legs[0].projection_date == legs[1].projection_date == max(today, due)
        assert legs[1].account_name == "Savings"
    for points in zip(*(a.daily for a in result.accounts), strict=True):
        assert sum(p.balance for p in points) == Decimal("1500")


def test_recurring_transfer_without_destination_name_uses_unknown() -> None:
    series = replace(_series(seed=_EPOCH, frequency="once"), to_account_id=2)
    result = project_transactions(series, _EPOCH, _EPOCH, today=_EPOCH)
    assert result[1].account_name == "(unknown)"
