"""Unit tests for the pure import matcher (``app.matching``, Phase 5).

The matcher is a pure derivation, so these tests are DB-free and drive every
branch to keep the module at 100% line coverage (``scripts/run-backend-tests.sh``
enforces that on derivation modules). The hypothesis property tests pin the
contract: never crashes on arbitrary input, is deterministic, and always ranks
the exact match first.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from app.matching import (
    CONFIDENT_THRESHOLD,
    Assignments,
    ManualCandidate,
    MatchCandidate,
    MatchEntry,
    ScoredMatch,
    amount_eligible,
    amount_score,
    assign,
    date_score,
    match,
    match_manual,
    payee_similarity,
)

D = Decimal


def _cand(
    occurrence_id: int,
    account_id: int,
    kind: str,
    payee: str,
    amount: Decimal,
    due: date,
) -> MatchCandidate:
    return MatchCandidate(
        occurrence_id=occurrence_id,
        account_id=account_id,
        kind=kind,
        payee=payee,
        scheduled_amount=amount,
        due_date=due,
    )


def _entry(
    account_id: int, payee: str, amount: Decimal, entry_date: date
) -> MatchEntry:
    return MatchEntry(
        account_id=account_id, payee=payee, amount=amount, entry_date=entry_date
    )


# ---- payee similarity -------------------------------------------------------


def test_payee_similarity_case_and_punctuation_insensitive() -> None:
    assert payee_similarity("ACME ELECTRIC SERVICE", "Acme Electric Service") == 1.0


def test_payee_similarity_strips_leading_the() -> None:
    assert payee_similarity("The Corner Market", "corner market") == 1.0


def test_payee_similarity_partial_overlap() -> None:
    score = payee_similarity("Acme Electric Service", "New Acme Electric")
    assert 0.0 < score < 1.0


def test_payee_similarity_both_empty() -> None:
    assert payee_similarity("!!!", "???") == 1.0


def test_payee_similarity_one_empty_is_zero() -> None:
    assert payee_similarity("Corner Market", "!!!") == 0.0


# ---- amount gates -----------------------------------------------------------


def test_amount_eligible_rejects_non_positive_scheduled() -> None:
    assert not amount_eligible(D("0"), D("10"))
    assert not amount_eligible(D("-10"), D("10"))


def test_amount_eligible_rejects_negative_actual() -> None:
    assert not amount_eligible(D("100"), D("-5"))


def test_amount_eligible_abs_cap_wins_for_large_amounts() -> None:
    # 10.00 off a 1000.00 scheduled is within the $25 absolute cap.
    assert amount_eligible(D("1000"), D("990"))


def test_amount_eligible_tolerance_for_drifted_amounts() -> None:
    # Variable utility bill: 200 vs 380 scheduled is ~47% off, within 50%.
    assert amount_eligible(D("380"), D("200"))


def test_amount_eligible_rejects_outside_every_tolerance() -> None:
    assert not amount_eligible(D("380"), D("80"))


def test_amount_score_zero_when_ineligible() -> None:
    assert amount_score(D("380"), D("80")) == 0.0


def test_amount_score_is_relative_closeness() -> None:
    assert amount_score(D("1000"), D("990")) == 0.99


def test_amount_score_zero_actual() -> None:
    assert amount_score(D("25"), D("0")) == 0.0


# ---- date closeness ---------------------------------------------------------


def test_date_score_same_day() -> None:
    assert date_score(date(2026, 8, 1), date(2026, 8, 1)) == 1.0


def test_date_score_decays_linearly() -> None:
    assert date_score(date(2026, 8, 1), date(2026, 8, 31)) == 0.5


def test_date_score_floor_at_zero() -> None:
    assert date_score(date(2026, 1, 1), date(2026, 8, 1)) == 0.0


# ---- match ------------------------------------------------------------------


def test_match_ranks_exact_match_first_and_confident() -> None:
    due = date(2026, 9, 1)
    entry = _entry(1, "Acme Power", D("-380.00"), due)
    exact = _cand(1, 1, "bill", "Acme Power", D("380.00"), due)
    decoy_amount = _cand(2, 1, "bill", "Acme Power", D("900.00"), due)
    decoy_payee = _cand(3, 1, "bill", "Elsewhere Co", D("380.00"), due)
    scored, best = match(entry, [decoy_amount, decoy_payee, exact], due)
    assert scored[0].candidate.occurrence_id == 1
    assert best is not None
    assert best.candidate.occurrence_id == 1
    assert best.score == 1.0


def test_match_filters_by_account() -> None:
    due = date(2026, 9, 1)
    entry = _entry(1, "Acme Power", D("-380.00"), due)
    other = _cand(1, 2, "bill", "Acme Power", D("380.00"), due)
    scored, best = match(entry, [other], due)
    assert scored == []
    assert best is None


def test_match_filters_by_sign_kind() -> None:
    due = date(2026, 9, 1)
    entry = _entry(1, "Payroll", D("2500.00"), due)  # positive = deposit
    bill_cand = _cand(1, 1, "bill", "Payroll", D("2500.00"), due)
    deposit_cand = _cand(2, 1, "deposit", "Payroll", D("2500.00"), due)
    scored, best = match(entry, [bill_cand, deposit_cand], due)
    # Only the deposit candidate survives the sign filter.
    assert [s.candidate.occurrence_id for s in scored] == [2]
    assert best is not None
    assert best.candidate.occurrence_id == 2


def test_match_filters_out_amount_ineligible() -> None:
    due = date(2026, 9, 1)
    entry = _entry(1, "Acme Power", D("-380.00"), due)
    way_off = _cand(1, 1, "bill", "Acme Power", D("3800.00"), due)
    scored, best = match(entry, [way_off], due)
    assert scored == []
    assert best is None


def test_match_best_none_below_confident_threshold() -> None:
    due = date(2026, 9, 1)
    entry = _entry(1, "Some Random Payee", D("-50.00"), due)
    # Payee has zero overlap, amount within tolerance, date far off.
    weak = _cand(1, 1, "bill", "Totally Different Name", D("55.00"), date(2020, 1, 1))
    scored, best = match(entry, [weak], due)
    # The candidate stays eligible but scores below the confident threshold.
    assert len(scored) == 1
    assert scored[0].score < CONFIDENT_THRESHOLD
    assert best is None


def test_match_sorts_by_score_descending() -> None:
    due = date(2026, 9, 1)
    entry = _entry(1, "Acme Electric Service", D("-200.00"), due)
    best_cand = _cand(1, 1, "bill", "Acme Electric Service", D("200.00"), due)
    mid_cand = _cand(2, 1, "bill", "Acme Electric", D("210.00"), due)
    low_cand = _cand(3, 1, "bill", "Acme", D("220.00"), due)
    scored, _best = match(entry, [low_cand, mid_cand, best_cand], due)
    scores = [s.score for s in scored]
    assert scores == sorted(scores, reverse=True)
    assert scored[0].candidate.occurrence_id == 1


# ---- hypothesis properties --------------------------------------------------


@given(
    account_id=st.integers(min_value=0, max_value=10),
    amount=st.decimals(
        min_value=1, max_value=1000, allow_nan=False, allow_infinity=False
    ),
    month=st.integers(min_value=1, max_value=12),
    day=st.integers(min_value=1, max_value=28),
)
@settings(max_examples=50)
def test_hypothesis_exact_match_always_ranks_first(
    account_id: int, amount: Decimal, month: int, day: int
) -> None:
    due = date(2026, month, day)
    payee = "Acme Power"
    entry = _entry(account_id, payee, -amount, due)  # negative amount -> bill
    exact = _cand(1, account_id, "bill", payee, amount, due)
    decoys = [
        _cand(2, account_id, "bill", "Elsewhere Co", amount, due),
        _cand(3, account_id, "bill", payee, amount + D("900"), due),
    ]
    scored, best = match(entry, decoys + [exact], due)
    assert scored[0].candidate.occurrence_id == exact.occurrence_id
    assert best is not None
    assert best.candidate.occurrence_id == exact.occurrence_id


@given(
    candidates=st.lists(
        st.builds(
            MatchCandidate,
            occurrence_id=st.integers(min_value=0, max_value=100),
            account_id=st.integers(min_value=0, max_value=3),
            kind=st.sampled_from(["bill", "deposit"]),
            payee=st.text(min_size=0, max_size=30),
            scheduled_amount=st.decimals(
                min_value=1, max_value=1000, allow_nan=False, allow_infinity=False
            ),
            due_date=st.dates(),
        ),
        max_size=20,
    ),
    payee=st.text(min_size=0, max_size=30),
    amount=st.decimals(
        min_value=-1000, max_value=1000, allow_nan=False, allow_infinity=False
    ),
    entry_date=st.dates(),
)
@settings(max_examples=50)
def test_hypothesis_match_never_crashes_and_is_deterministic(
    candidates: list[MatchCandidate], payee: str, amount: Decimal, entry_date: date
) -> None:
    entry = _entry(1, payee, amount, entry_date)
    asof = date(2026, 9, 1)
    scored_a, best_a = match(entry, candidates, asof)
    scored_b, best_b = match(entry, list(candidates), asof)
    assert [s.candidate.occurrence_id for s in scored_a] == [
        s.candidate.occurrence_id for s in scored_b
    ]
    assert best_a == best_b
    for s in scored_a:
        assert isinstance(s, ScoredMatch)
        assert 0.0 <= s.score <= 1.0
    if scored_a:
        assert scored_a[0].score == max(x.score for x in scored_a)


# ---- match_manual (issue #0035) ----------------------------------------------


def _man(
    entry_id: int,
    account_id: int,
    payee: str,
    amount: Decimal,
    entry_date: date,
) -> ManualCandidate:
    return ManualCandidate(
        entry_id=entry_id,
        account_id=account_id,
        payee=payee,
        amount=amount,
        entry_date=entry_date,
    )


def test_match_manual_confident_exact_match() -> None:
    # A negative imported row should confidently reconcile to the same negative
    # manual entry: same payee, same magnitude, same date.
    entry = _entry(1, "ACME", D("-250.00"), date(2026, 3, 5))
    manual = _man(
        entry_id=501,
        account_id=1,
        payee="ACME",
        amount=D("-250.00"),
        entry_date=date(2026, 3, 5),
    )
    scored, best = match_manual(entry, [manual], date(2026, 3, 5))
    assert best is not None
    # the manual entry id is surfaced on the mapped candidate ("occurrence_id")
    assert best.candidate.occurrence_id == 501
    assert len(scored) == 1
    assert best.candidate.kind == "bill"  # negative manual -> bill gate


def test_match_manual_positive_matches_deposit_manual() -> None:
    entry = _entry(1, "Payroll", D("1200.00"), date(2026, 3, 5))
    manual = _man(
        entry_id=77,
        account_id=1,
        payee="Payroll",
        amount=D("1200.00"),
        entry_date=date(2026, 3, 5),
    )
    _scored, best = match_manual(entry, [manual], date(2026, 3, 5))
    assert best is not None
    assert best.candidate.occurrence_id == 77
    assert best.candidate.kind == "deposit"


def test_match_manual_sign_mismatch_is_rejected() -> None:
    # positive imported row vs negative manual row -> no eligible candidate.
    entry = _entry(1, "ACME", D("250.00"), date(2026, 3, 5))
    manual = _man(
        entry_id=501,
        account_id=1,
        payee="ACME",
        amount=D("-250.00"),
        entry_date=date(2026, 3, 5),
    )
    _scored, best = match_manual(entry, [manual], date(2026, 3, 5))
    assert best is None


def test_match_manual_different_account_is_rejected() -> None:
    entry = _entry(1, "ACME", D("-250.00"), date(2026, 3, 5))
    manual = _man(
        entry_id=501,
        account_id=2,
        payee="ACME",
        amount=D("-250.00"),
        entry_date=date(2026, 3, 5),
    )
    _scored, best = match_manual(entry, [manual], date(2026, 3, 5))
    assert best is None


def test_match_manual_amount_gate_rejects_clearly_different() -> None:
    entry = _entry(1, "ACME", D("-250.00"), date(2026, 3, 5))
    manual = _man(
        entry_id=501,
        account_id=1,
        payee="ACME",
        amount=D("-12.00"),
        entry_date=date(2026, 3, 5),
    )
    _scored, best = match_manual(entry, [manual], date(2026, 3, 5))
    assert best is None


def test_match_manual_ranks_best_first_across_candidates() -> None:
    entry = _entry(1, "ACME", D("-250.00"), date(2026, 3, 5))
    near = _man(
        entry_id=2,
        account_id=1,
        payee="ACME",
        amount=D("-250.00"),
        entry_date=date(2026, 3, 5),
    )
    other = _man(
        entry_id=3,
        account_id=1,
        payee="Other Vendor",
        amount=D("-250.00"),
        entry_date=date(2026, 3, 5),
    )
    _scored, best = match_manual(entry, [other, near], date(2026, 3, 5))
    assert best is not None
    assert best.candidate.occurrence_id == 2  # the exact-payee manual entry
    assert _scored[0].candidate.occurrence_id == 2


def test_match_manual_date_and_amount_dominate_over_payee() -> None:
    # Issue #0039: the bank's payee text drifts from the hand-typed entry, but an
    # exact same-date, same-amount match must still be confidently proposed
    # (amount 0.40 + date 0.40 dominate payee 0.20).
    entry = _entry(
        1, "WEB TRANSFER TO EXAMPLE SAVINGS", D("-600.00"), date(2026, 8, 19)
    )
    manual = _man(
        entry_id=501,
        account_id=1,
        payee="Household Reserve",
        amount=D("-600.00"),
        entry_date=date(2026, 8, 19),
    )
    scored, best = match_manual(entry, [manual], date(2026, 8, 19))
    assert best is not None
    assert best.candidate.occurrence_id == 501
    # Amount+date carry the decision despite the weak payee overlap.
    assert best.score >= CONFIDENT_THRESHOLD
    assert len(scored) == 1


# ---- batch assignment (issues #0041, #0440) ----------------------------------

_DAY = date(2026, 9, 1)


def _bill(oid: int, payee: str = "Acme Power", due: date = _DAY) -> MatchCandidate:
    return _cand(oid, 1, "bill", payee, D("380.00"), due)


def _manual(entry_id: int, payee: str, amount: str, on: date = _DAY) -> ManualCandidate:
    return ManualCandidate(
        entry_id=entry_id, account_id=1, payee=payee, amount=D(amount), entry_date=on
    )


def _targets(out: Assignments) -> dict[int, tuple[str, int]]:
    return {
        e: (a.winner, a.match.candidate.occurrence_id) for e, a in out.links.items()
    }


def test_assign_nothing_when_nothing_is_confident() -> None:
    entry = _entry(1, "Unknown", D("-45.50"), _DAY)
    assert assign([(1, entry)], [_bill(10)], [], _DAY) == Assignments({}, frozenset())


def test_assign_exact_manual_outranks_in_tolerance_bill() -> None:
    # #0041: the bill is ~$200 off but still confident on its own.
    entry = _entry(1, "Acme Power", D("-400.00"), _DAY)
    bill = _cand(10, 1, "bill", "Totally Unrelated Utility", D("600.00"), _DAY)
    out = assign([(1, entry)], [bill], [_manual(501, "Acme Power", "-400.00")], _DAY)
    assert _targets(out) == {1: ("manual", 501)}


def test_assign_equal_scores_go_to_the_bill() -> None:
    entry = _entry(1, "Acme Power", D("-380.00"), _DAY)
    out = assign(
        [(1, entry)], [_bill(10)], [_manual(501, "Acme Power", "-380.00")], _DAY
    )
    assert _targets(out) == {1: ("bill", 10)}


def test_assign_gives_a_contested_bill_to_the_higher_score_in_any_order() -> None:
    # #0440: the closer date wins the bill whichever entry is listed first, and
    # the loser falls back to its next-best confident bill.
    near = _entry(1, "Acme Power", D("-380.00"), _DAY + timedelta(days=1))
    far = _entry(1, "Acme Power", D("-380.00"), _DAY + timedelta(days=5))
    bills = [_bill(10), _bill(20, due=_DAY + timedelta(days=30))]
    for order in ([(1, near), (2, far)], [(2, far), (1, near)]):
        assert _targets(assign(order, bills, [], _DAY)) == {
            1: ("bill", 10),
            2: ("bill", 20),
        }


def test_assign_same_amount_same_date_entries_share_nothing() -> None:
    # Ties go to the lower entry id; the other gets nothing confident.
    same = _entry(1, "Acme Power", D("-380.00"), _DAY)
    out = assign([(7, same), (3, same)], [_bill(10)], [], _DAY)
    assert _targets(out) == {3: ("bill", 10)}
    assert out.lost == {(7, 10)}


def test_assign_loser_falls_back_to_a_manual_entry() -> None:
    exact = _entry(1, "Acme Power", D("-380.00"), _DAY)
    later = _entry(1, "Acme Power", D("-380.00"), _DAY + timedelta(days=3))
    manual = _manual(501, "Acme Power", "-380.00", _DAY + timedelta(days=10))
    out = assign([(1, exact), (2, later)], [_bill(10)], [manual], _DAY)
    assert _targets(out) == {1: ("bill", 10), 2: ("manual", 501)}
    assert out.lost == {(2, 10)}


def test_assign_never_proposes_a_rejected_pair() -> None:
    entry = _entry(1, "Acme Power", D("-380.00"), _DAY)
    bills = [_bill(10), _bill(20, due=_DAY + timedelta(days=2))]
    out = assign([(1, entry)], bills, [], _DAY, frozenset({(1, 10)}))
    assert _targets(out) == {1: ("bill", 20)}


@settings(max_examples=60, deadline=None)
@given(
    st.lists(
        st.tuples(st.integers(min_value=0, max_value=20), st.integers(380, 420)),
        min_size=1,
        max_size=6,
    )
)
def test_assign_never_shares_a_target(rows: list[tuple[int, int]]) -> None:
    entries = [
        (i, _entry(1, "Acme Power", D(-amount), _DAY + timedelta(days=offset)))
        for i, (offset, amount) in enumerate(rows)
    ]
    bills = [_bill(10), _bill(20, due=_DAY + timedelta(days=7))]
    manuals = [_manual(501, "Acme Power", "-400.00", _DAY + timedelta(days=3))]
    out = assign(entries, bills, manuals, _DAY)
    targets = [(a.winner, a.match.candidate.occurrence_id) for a in out.links.values()]
    assert len(targets) == len(set(targets))
    assert all(a.match.score >= CONFIDENT_THRESHOLD for a in out.links.values())
    assert _targets(assign(list(reversed(entries)), bills, manuals, _DAY)) == _targets(
        out
    )
