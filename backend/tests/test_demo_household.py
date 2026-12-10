"""The synthetic demo household generator, as a pure function (#0421)."""

from __future__ import annotations

import re
from collections import Counter
from datetime import date
from decimal import Decimal

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.demo_household import (
    DEMO_ROUTING,
    KNOWN_PAYEES,
    OVERLAP_ACCOUNT,
    Household,
    balance_through,
    generate,
    projected_lows,
    render_qfx,
)
from app.ofx import parse_ofx

AS_OF = date(2026, 10, 28)

seeds = st.integers(min_value=0, max_value=2**32)
as_of_dates = st.dates(min_value=date(2015, 1, 1), max_value=date(2035, 12, 31))
properties = settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)


def _texts(household: Household) -> list[str]:
    """Every free-text value the database or a statement will carry."""
    values: list[str | None] = [household.home_city]
    for account in household.accounts:
        values += [account.name, account.institution, account.account_number]
    for entry in household.entries:
        values += [entry.payee, entry.memo, entry.check_num, entry.fitid]
    for item in household.recurring:
        values += [item.payee, item.memo]
    for statement in household.statements:
        for txn in statement.transactions:
            values += [txn.name, txn.memo, txn.fitid]
    values += list(household.payees) + list(household.labels)
    return [value for value in values if value]


@properties
@given(seed=seeds, as_of=as_of_dates)
def test_the_same_inputs_give_the_same_rows(seed: int, as_of: date) -> None:
    assert generate(seed, as_of) == generate(seed, as_of)


def test_a_different_seed_gives_a_different_household() -> None:
    first, second = generate(1, AS_OF), generate(2, AS_OF)
    assert first.entries != second.entries
    assert len(first.entries) > 2000 and len(second.entries) > 2000


@properties
@given(seed=seeds, as_of=as_of_dates)
def test_every_transfer_pair_nets_to_zero_across_two_accounts(
    seed: int, as_of: date
) -> None:
    household = generate(seed, as_of)
    assert household.transfers
    legs = Counter[int]()
    for transfer in household.transfers:
        out = household.entries[transfer.from_entry]
        into = household.entries[transfer.to_entry]
        assert out.account != into.account
        assert out.amount + into.amount == 0
        assert out.amount < 0
        assert out.date == into.date
        assert out.kind == into.kind == "transfer"
        legs.update((transfer.from_entry, transfer.to_entry))
    assert max(legs.values()) == 1
    # Every transfer row in the ledger belongs to exactly one pair.
    assert {e.index for e in household.entries if e.kind == "transfer"} == set(legs)


@properties
@given(seed=seeds, as_of=as_of_dates)
def test_amount_signs_match_the_entry_and_recurring_kinds(
    seed: int, as_of: date
) -> None:
    household = generate(seed, as_of)
    for entry in household.entries:
        if entry.kind == "withdrawal":
            assert entry.amount < 0
        if entry.kind == "deposit":
            assert entry.amount > 0
        assert entry.amount != 0
    items = {item.key: item for item in household.recurring}
    for item in items.values():
        assert item.amount > 0
    for occurrence in household.occurrences:
        if occurrence.entry is None:
            continue
        entry = household.entries[occurrence.entry]
        if items[occurrence.item].kind == "bill":
            assert entry.amount < 0
        else:
            assert entry.amount > 0
        if occurrence.scheduled_amount is not None:
            assert occurrence.scheduled_amount > 0


@properties
@given(seed=seeds, as_of=as_of_dates)
def test_no_entered_row_is_dated_after_as_of(seed: int, as_of: date) -> None:
    household = generate(seed, as_of)
    assert max(entry.date for entry in household.entries) <= as_of
    assert min(entry.date for entry in household.entries) >= household.start
    for entry in household.entries:
        if entry.source == "imported":
            assert entry.date <= household.cutoff
    for occurrence in household.occurrences:
        if occurrence.status != "pending":
            assert occurrence.due_date <= as_of
    for record in household.imports:
        assert record.imported_at.date() <= as_of


@properties
@given(seed=seeds, as_of=as_of_dates)
def test_each_card_statement_balance_matches_its_own_entries(
    seed: int, as_of: date
) -> None:
    household = generate(seed, as_of)
    cards = [account for account in household.accounts if account.kind == "credit"]
    assert len(cards) == 2
    for card in cards:
        assert card.statement_balance_asof is not None
        # What the bank reported at the last import.
        assert card.statement_balance_asof == household.cutoff
        assert card.statement_balance is not None and card.statement_balance < 0
        assert card.statement_balance == balance_through(
            household, card.key, card.statement_balance_asof
        )


@properties
@given(seed=seeds, as_of=as_of_dates)
def test_output_contains_no_real_person_address_or_account_identifier(
    seed: int, as_of: date
) -> None:
    household = generate(seed, as_of)
    for account in household.accounts:
        assert account.account_number.startswith("DEMO-")
        assert account.routing_number in (None, DEMO_ROUTING)
    allowed = KNOWN_PAYEES | {item.payee for item in household.recurring if item.payee}
    assert {entry.payee for entry in household.entries} <= allowed
    for text in _texts(household):
        assert "@" not in text, text
        assert not re.search(r"\d{3}[-. )]+\d{3}[-. ]\d{4}", text), text  # phone
        assert not re.search(r"\b\d{3}-\d{2}-\d{4}\b", text), text  # SSN
        street = r"\b\d+ \w+ (St|Street|Ave|Avenue|Rd|Road|Dr|Drive|Ln|Lane|Blvd)\b"
        assert not re.search(street, text, re.IGNORECASE), text
        # Long digit runs are account or card numbers; fitids are DEMO-coded.
        if not text.startswith("DEMO"):
            assert not re.search(r"\d{9,}", text), text


@properties
@given(seed=seeds, as_of=as_of_dates)
def test_statements_round_trip_through_the_parser(seed: int, as_of: date) -> None:
    household = generate(seed, as_of)
    accounts = {account.key: account for account in household.accounts}
    fitids = {entry.fitid for entry in household.entries if entry.fitid}
    # An account with no activity that week has no statement; the cards always do.
    held_back = {"card_a", "card_b"}
    assert held_back <= {s.account for s in household.statements} <= set(accounts)
    for statement in household.statements:
        account = accounts[statement.account]
        parsed = parse_ofx(render_qfx(statement, account))
        assert parsed.account_number == account.account_number
        assert parsed.routing_number == account.routing_number
        assert parsed.source_kind == {"checking": "bank", "savings": "bank"}.get(
            account.kind, account.kind
        )
        assert parsed.ledger_balance == statement.ledger_balance
        assert [
            (t.date, t.amount, t.fitid, t.name, t.memo, t.check_num)
            for t in parsed.transactions
        ] == [
            (t.date, t.amount, t.fitid, t.name, t.memo, t.check_num)
            for t in statement.transactions
        ]
        held = statement.transactions[statement.overlap_count :]
        repeated = statement.transactions[: statement.overlap_count]
        assert all(household.cutoff < t.date <= as_of for t in held)
        assert all(t.date <= household.cutoff and t.fitid in fitids for t in repeated)
        assert not {t.fitid for t in held} & fitids
        if statement.account != OVERLAP_ACCOUNT:
            assert statement.overlap_count == 0


def test_the_household_has_what_every_page_needs() -> None:
    household = generate(421, AS_OF)
    kinds = Counter(account.kind for account in household.accounts)
    assert kinds == {"checking": 2, "savings": 1, "credit": 2, "heloc": 1}
    assert 2000 < len(household.entries) < 6000

    statuses = Counter(o.status for o in household.occurrences)
    assert statuses["entered"] > 400 and statuses["skipped"] >= 1
    links = Counter((o.link_source, o.link_status) for o in household.occurrences)
    assert links[("auto", "proposed")] >= 1 and links[("auto", "accepted")] > 400
    assert any(not item.active for item in household.recurring)
    assert any(item.to_account for item in household.recurring)
    assert all(item.label for item in household.recurring if not item.to_account)

    # One price increase: a series whose recorded amounts differ over time.
    amounts: dict[int, set[Decimal]] = {}
    for occurrence in household.occurrences:
        if occurrence.scheduled_amount is not None:
            amounts.setdefault(occurrence.item, set()).add(occurrence.scheduled_amount)
    assert any(len(values) > 1 for values in amounts.values())

    assert household.heloc_snapshots
    heloc = next(a for a in household.accounts if a.kind == "heloc")
    assert balance_through(household, heloc.key, household.cutoff) < 0
    for account in household.accounts:
        if account.kind == "checking":
            assert balance_through(household, account.key, household.cutoff) > 0

    trip = [e for e in household.entries if household.home_city not in (e.memo or "")]
    assert any(e.label == "Travel" for e in trip)


@properties
@given(seed=seeds, as_of=as_of_dates)
def test_most_rows_are_imported_and_a_few_are_left_unlabelled(
    seed: int, as_of: date
) -> None:
    household = generate(seed, as_of)
    imported = [e for e in household.entries if e.source == "imported"]
    manual = [e for e in household.entries if e.source == "manual"]
    assert manual and len(imported) > 20 * len(manual)
    assert all(e.fitid is None and e.import_key is None for e in manual)
    assert all(e.fitid and e.import_key is not None for e in imported)
    counts = Counter(e.import_key for e in imported)
    assert {r.key: r.inserted_count for r in household.imports} == counts

    spending = [
        e
        for e in household.entries
        if e.kind == "manual" and e.amount < 0 and e.trntype == "DEBIT"
    ]
    unlabelled = sum(1 for e in spending if e.label is None)
    assert 0.03 < unlabelled / len(spending) < 0.12


@properties
@given(seed=seeds, as_of=as_of_dates)
def test_only_a_few_bills_are_past_due_on_as_of(seed: int, as_of: date) -> None:
    household = generate(seed, as_of)
    active = {item.key for item in household.recurring if item.active}
    past_due = [
        o
        for o in household.occurrences
        if o.status == "pending" and o.item in active and o.due_date < as_of
    ]
    assert 1 <= len(past_due) <= 4
    # The held-back month's other payments were entered by hand.
    by_hand = [o for o in household.occurrences if o.due_date > household.cutoff]
    assert any(o.link_source == "manual" for o in by_hand)
    for occurrence in by_hand:
        if occurrence.entry is not None:
            assert household.entries[occurrence.entry].source == "manual"


@properties
@given(seed=seeds, as_of=as_of_dates)
def test_the_forecast_dips_toward_zero_but_never_below(seed: int, as_of: date) -> None:
    household = generate(seed, as_of)
    lows = projected_lows(household.recurring, as_of)
    for account in household.accounts:
        if account.kind != "checking":
            continue
        today = balance_through(household, account.key, as_of)
        assert today + lows[account.key] > 0, account.key
    joint = balance_through(household, "joint", as_of) + lows["joint"]
    # Usually $250-900; higher only when a past dip set the opening instead.
    assert joint < 1500
