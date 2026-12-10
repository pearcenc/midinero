"""Pure spending-by-label derivations.

This module deliberately has no database or ORM imports. The API supplies the
complete, date-bounded transaction/label facts and this function performs the
business rule in exact ``Decimal`` arithmetic.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class SpendingTransaction:
    amount: Decimal
    kind: str
    label_id: int | None


@dataclass(frozen=True)
class SpendingTotals:
    """Exact spending magnitudes: per label, plus the uncategorized remainder.

    ``unlabelled`` is not a label. It is the spending that carries no label,
    reported so the bars account for the period's whole spend instead of
    silently omitting whatever has not been categorized yet (#0194).
    """

    by_label: dict[int, Decimal]
    unlabelled: Decimal


def spending_by_label(transactions: Iterable[SpendingTransaction]) -> SpendingTotals:
    """Return exact spending magnitudes grouped by each transaction's one label.

    Transfers are excluded and only outflows count; an unlabelled transaction
    contributes its magnitude to ``unlabelled`` under the same rules.
    """
    by_label: dict[int, Decimal] = {}
    unlabelled = Decimal("0")
    for transaction in transactions:
        if transaction.kind == "transfer" or transaction.amount >= 0:
            continue
        magnitude = -transaction.amount
        if transaction.label_id is None:
            unlabelled += magnitude
        else:
            by_label[transaction.label_id] = (
                by_label.get(transaction.label_id, Decimal("0")) + magnitude
            )
    return SpendingTotals(by_label=by_label, unlabelled=unlabelled)
