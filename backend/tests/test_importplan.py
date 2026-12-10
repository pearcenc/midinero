"""Tests for app.importplan — the import insert/skip split (100% coverage)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.importplan import plan_import
from app.ofx import OfxTxn


def _txn(fitid: str | None, name: str) -> OfxTxn:
    return OfxTxn(
        trntype="DEBIT",
        date=date(2026, 1, 1),
        amount=Decimal("-1.00"),
        fitid=fitid,
        name=name,
    )


def test_plan_all_new_inserts() -> None:
    plan = plan_import([_txn("a", "A"), _txn("b", "B")], set())
    assert len(plan.to_insert) == 2
    assert len(plan.skipped) == 0


def test_plan_existing_fitids_skipped() -> None:
    # Both "a" transactions share a fitid already present, so both are skipped.
    plan = plan_import([_txn("a", "A"), _txn("b", "B"), _txn("a", "A2")], {"a"})
    assert [t.name for t in plan.to_insert] == ["B"]
    assert [t.name for t in plan.skipped] == ["A", "A2"]


def test_plan_null_fitid_never_deduped() -> None:
    # A transaction with no FITID has no dedup key, so it always inserts even
    # when the identifier set overlaps.
    plan = plan_import([_txn(None, "N1"), _txn(None, "N2")], {"x"})
    assert len(plan.to_insert) == 2
    assert len(plan.skipped) == 0


def test_plan_reimports_everything_skipped() -> None:
    txns = [_txn("a", "A"), _txn("b", "B")]
    plan = plan_import(txns, {"a", "b"})
    assert plan.to_insert == ()
    assert len(plan.skipped) == 2


def test_plan_in_file_duplicate_skipped() -> None:
    # A FITID appearing twice inside a single file is inserted once and skipped
    # the second time, so the (account_id, fitid) unique index is never tripped.
    plan = plan_import([_txn("x", "X1"), _txn("x", "X2")], set())
    assert [t.name for t in plan.to_insert] == ["X1"]
    assert [t.name for t in plan.skipped] == ["X2"]


def test_plan_in_file_duplicate_mix() -> None:
    plan = plan_import(
        [_txn("a", "A1"), _txn(None, "N"), _txn("a", "A2"), _txn("b", "B")],
        set(),
    )
    assert [t.name for t in plan.to_insert] == ["A1", "N", "B"]
    assert [t.name for t in plan.skipped] == ["A2"]


# ---- cross-source content dedup (Money register vs bank QFX) ----------------


def test_plan_skips_content_duplicate_across_sources() -> None:
    # The same real transaction first arrived under a different key (a Money
    # posting is "mny:<htrn>" while the bank's QFX row is "202605261"), so the
    # fitid is new but (date, amount) already matches -> skip.
    txns = [_txn("202605261", "Dupe")]
    existing_contents = [(date(2026, 1, 1), Decimal("-1.00"))]
    plan = plan_import(txns, set(), existing_contents)
    assert plan.to_insert == ()
    assert [t.name for t in plan.skipped] == ["Dupe"]


def test_plan_content_multiplicity_keeps_distinct_rows() -> None:
    # The account already holds two identical -1.00 rows on 01-01 (e.g. two
    # same-day transfers); the file carries three. Two are duplicates, the
    # third is a genuinely distinct transaction that must still insert.
    existing_contents = [
        (date(2026, 1, 1), Decimal("-1.00")),
        (date(2026, 1, 1), Decimal("-1.00")),
    ]
    txns = [_txn("a", "A"), _txn("b", "B"), _txn("c", "C")]
    plan = plan_import(txns, set(), existing_contents)
    assert [t.name for t in plan.to_insert] == ["C"]
    assert [t.name for t in plan.skipped] == ["A", "B"]


def test_plan_content_fitid_and_content_both_apply() -> None:
    # The fitid rule is authoritative and takes precedence; content dedup then
    # applies to the rows that survive it.
    txns = [_txn("dup", "FitidDup"), _txn("new", "ContentDup")]
    plan = plan_import(txns, {"dup"}, [(date(2026, 1, 1), Decimal("-1.00"))])
    assert plan.to_insert == ()
    assert [t.name for t in plan.skipped] == ["FitidDup", "ContentDup"]


def test_plan_content_match_requires_same_amount() -> None:
    # Only the same (date, signed-amount) is treated as a duplicate; a row that
    # merely shares the date but differs in amount is new.
    txns = [_txn("x", "Cash")]  # amount -1.00 on 2026-01-01
    existing_contents = [(date(2026, 1, 1), Decimal("-2.00"))]
    plan = plan_import(txns, set(), existing_contents)
    assert [t.name for t in plan.to_insert] == ["Cash"]
    assert plan.skipped == ()
