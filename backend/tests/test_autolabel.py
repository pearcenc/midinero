"""Complete unit coverage for the pure import auto-label derivation."""

import pytest

from app.autolabel import LabelledPayee, infer_label_id


def _fact(entry_id: int, payee: str, label_id: int) -> LabelledPayee:
    return LabelledPayee(entry_id=entry_id, payee=payee, label_id=label_id)


def test_requires_two_distinct_similar_entries() -> None:
    facts = [_fact(1, "ACME MARKET #123", 7)]
    assert infer_label_id("Acme Market 456", facts) is None


def test_top_support_tie_leaves_entry_unclassified() -> None:
    facts = [
        _fact(1, "ACME MARKET #123", 7),
        _fact(2, "Acme Market 456", 7),
        _fact(1, "ACME MARKET #123", 9),
        _fact(2, "Acme Market 456", 9),
        _fact(3, "Different Merchant", 4),
    ]
    assert infer_label_id("Acme Market 789", facts) is None


def test_duplicate_evidence_row_does_not_create_consensus() -> None:
    fact = _fact(1, "Acme", 7)
    assert infer_label_id("Acme", [fact, fact]) is None


def test_empty_payee_never_infers() -> None:
    assert infer_label_id("  ", [_fact(1, "", 7), _fact(2, "!!!", 7)]) is None
    assert infer_label_id("!!!", [_fact(1, "???", 7), _fact(2, "...", 7)]) is None


def test_thresholds_are_configurable_for_explicit_edge_cases() -> None:
    facts = [_fact(1, "Exact", 3)]
    assert (
        infer_label_id("Exact", facts, minimum_support=1, similarity_threshold=1.0) == 3
    )


@pytest.mark.parametrize(
    ("payee", "expected"),
    [
        ("  Market   Square  ", "market square"),
        ("MARKET SQUARE", "market square"),
        ("Market\tSquare", "market square"),
        ("Café Ünïcode", "café ünïcode"),
        ("", ""),
    ],
)
def test_the_payee_key_trims_collapses_and_folds(payee: str, expected: str) -> None:
    from app.autolabel import payee_key

    assert payee_key(payee) == expected


def test_only_the_best_supported_label_is_inferred() -> None:
    facts = [
        _fact(1, "Acme Market", 7),
        _fact(2, "Acme Market", 7),
        _fact(3, "Acme Market", 7),
        _fact(4, "Acme Market", 9),
        _fact(5, "Acme Market", 9),
    ]
    assert infer_label_id("Acme Market", facts) == 7
    assert infer_label_id("Acme Market", list(reversed(facts))) == 7


def test_duplicate_evidence_cannot_break_a_top_support_tie() -> None:
    facts = [
        _fact(1, "Acme Market", 7),
        _fact(2, "Acme Market", 7),
        _fact(3, "Acme Market", 9),
        _fact(4, "Acme Market", 9),
    ]
    assert infer_label_id("Acme Market", facts + [facts[0]] * 5) is None


def test_numeric_noise_payee_never_infers() -> None:
    assert infer_label_id("123 #456", [_fact(1, "123", 7)] * 2) is None
