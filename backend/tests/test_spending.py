"""Pure tests for exact spending-by-label aggregation."""

from decimal import Decimal

from app.spending import SpendingTransaction, spending_by_label


def tx(amount: str, kind: str, label_id: int | None = None) -> SpendingTransaction:
    return SpendingTransaction(Decimal(amount), kind, label_id)


def test_only_negative_non_transfer_rows_contribute_and_magnitude_is_positive() -> None:
    totals = spending_by_label(
        [
            tx("-12.34", "withdrawal", 1),
            tx("25.00", "deposit", 1),
            tx("-9.00", "transfer", 1),
        ]
    )
    assert totals.by_label == {1: Decimal("12.34")}
    assert totals.unlabelled == Decimal("0")


def test_each_row_counts_once_under_its_one_label() -> None:
    totals = spending_by_label(
        [tx("-10.10", "withdrawal", 1), tx("-2.25", "manual", 2), tx("-1", "manual", 2)]
    )
    assert totals.by_label == {1: Decimal("10.10"), 2: Decimal("3.25")}
    assert totals.unlabelled == Decimal("0")


def test_unlabelled_outflows_accumulate_under_the_same_rules() -> None:
    totals = spending_by_label(
        [
            tx("-10.01", "withdrawal"),
            tx("-0.99", "manual"),
            tx("40.00", "deposit"),
            tx("-99.00", "transfer"),
        ]
    )
    assert totals.by_label == {}
    assert totals.unlabelled == Decimal("11.00")


def test_labelled_and_unlabelled_spending_are_reported_side_by_side() -> None:
    totals = spending_by_label(
        [tx("-10.10", "withdrawal", 1), tx("-2.25", "manual"), tx("-0.05", "manual")]
    )
    assert totals.by_label == {1: Decimal("10.10")}
    assert totals.unlabelled == Decimal("2.30")


def test_empty_input_reports_no_labels_and_no_unlabelled_spending() -> None:
    totals = spending_by_label([])
    assert totals.by_label == {}
    assert totals.unlabelled == Decimal("0")
