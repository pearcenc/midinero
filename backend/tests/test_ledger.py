"""Tests for app.ledger — display-status and balance-attach helpers (100%)."""

from __future__ import annotations

from decimal import Decimal

from app.ledger import (
    MATCH_CAN_MATCH,
    MATCH_MATCHED,
    MATCH_NO_MATCH,
    STATUS_IMPORTED,
    STATUS_IMPORTED_EDITED,
    STATUS_MANUAL,
    STATUS_MONEY_IMPORTED,
    STATUS_MONEY_IMPORTED_EDITED,
    attach_balances,
    entry_status,
    match_state,
)


def test_entry_status_manual() -> None:
    assert entry_status("manual", False) == STATUS_MANUAL
    assert entry_status("manual", True) == STATUS_MANUAL


def test_entry_status_imported_unedited() -> None:
    assert entry_status("imported", False) == STATUS_IMPORTED


def test_entry_status_imported_edited() -> None:
    assert entry_status("imported", True) == STATUS_IMPORTED_EDITED


def test_entry_status_money_imported_unedited() -> None:
    assert entry_status("money_imported", False) == STATUS_MONEY_IMPORTED


def test_entry_status_money_imported_edited() -> None:
    assert entry_status("money_imported", True) == STATUS_MONEY_IMPORTED_EDITED


# ---- match_state (issue #0021, three-state model) -------------------------


def test_match_state_accepted_is_matched_regardless_of_source() -> None:
    # Once accepted, a row is matched no matter what source it came from.
    assert match_state("imported", True) == MATCH_MATCHED
    assert match_state("money_imported", True) == MATCH_MATCHED
    assert match_state("manual", True) == MATCH_MATCHED


def test_match_state_imported_unmatched_is_can_match() -> None:
    assert match_state("imported", False) == MATCH_CAN_MATCH


def test_match_state_money_imported_unmatched_is_no_match() -> None:
    # Money history is imported as-is and never offered a match (issue #0015/#0021).
    assert match_state("money_imported", False) == MATCH_NO_MATCH


def test_match_state_manual_unmatched_is_no_match() -> None:
    assert match_state("manual", False) == MATCH_NO_MATCH


def test_match_state_exposes_exactly_three_values() -> None:
    # `match_state` is a closed three-value model — every (source, accepted)
    # pair lands on one of the three, and nothing else.
    sources = ["manual", "imported", "money_imported"]
    accepted_values = [False, True]
    values = {match_state(s, a) for s in sources for a in accepted_values}
    assert values == {MATCH_MATCHED, MATCH_CAN_MATCH, MATCH_NO_MATCH}


def test_attach_balances_compares_per_page() -> None:
    rows = [_Row(Decimal("5")), _Row(Decimal("-1")), _Row(Decimal("2"))]
    assert attach_balances(rows, Decimal("0")) == [
        Decimal("5"),
        Decimal("4"),
        Decimal("6"),
    ]


class _Row:
    def __init__(self, amount: Decimal) -> None:
        self.amount = amount
