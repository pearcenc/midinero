"""Pure import planning — split incoming transactions into inserts vs skips.

OFX dedup works on ``(account_id, fitid)``: a transaction whose ``fitid`` already
exists in the target account is a re-import and must be skipped. That key is
only unique within a single import source, so a transaction can slip through and
be re-inserted when the *same* real money first arrived via a different source
that has no shared fitid — most importantly the Microsoft Money register, whose
rows carry ``fitid = "mny:<htrn>"`` while the bank's own QFX carries the bank's
FITID (e.g. ``202605261``).

To bridge that gap, planning also recognises a row whose ``(date, signed-amount)``
is already held by the target account as an already-imported duplicate even when
its ``fitid`` is new, accounting for multiplicity so a genuinely distinct
transaction that happens to share an already-consumed ``(date, amount)`` is
still inserted. This module decides which of a freshly-parsed set of transactions
to insert and which to skip — a pure split with no I/O, tested to 100% line
coverage in ``tests/test_importplan.py``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.ofx import OfxTxn

__all__ = ["ImportPlan", "plan_import"]


@dataclass(frozen=True)
class ImportPlan:
    """The outcome of planning an import."""

    to_insert: tuple[OfxTxn, ...]
    skipped: tuple[OfxTxn, ...]


def plan_import(
    txns: Iterable[OfxTxn],
    existing_fitids: set[str],
    existing_contents: Iterable[tuple[date, Decimal]] = (),
) -> ImportPlan:
    """Split *txns* into those to insert and those to skip.

    A transaction is skipped when any of these holds:

    * it has a non-null ``fitid`` that is already in *existing_fitids* — or that
      already appeared earlier in *txns* itself — so re-imports and in-file
      duplicates are both dropped instead of tripping the ``(account_id, fitid)``
      unique index; or
    * its ``(date, signed-amount)`` is already held by the target account
      (*existing_contents*), compared count-aware so a distinct real transaction
      that merely shares an already-consumed ``(date, amount)`` is still
      inserted.

    The content rule closes the cross-source gap where the Money register and the
    bank's QFX carry the same money under different keys; the fitid rule stays
    authoritative for same-source re-imports.

    Transactions with a null ``fitid`` and a brand-new ``(date, amount)`` are
    always inserted (no dedup key).
    """
    seen_fitids = set(existing_fitids)
    content_counts: Counter[tuple[date, Decimal]] = Counter(existing_contents)
    used: Counter[tuple[date, Decimal]] = Counter()

    to_insert: list[OfxTxn] = []
    skipped: list[OfxTxn] = []
    for txn in txns:
        if txn.fitid is not None and txn.fitid in seen_fitids:
            skipped.append(txn)
            continue
        key = (txn.date, txn.amount)
        if used[key] < content_counts[key]:
            # The account already holds this exact (date, signed-amount) row
            # and we have not yet accounted for it -> a re-import, skip it.
            skipped.append(txn)
        else:
            to_insert.append(txn)
        used[key] += 1
        if txn.fitid is not None:
            seen_fitids.add(txn.fitid)
    return ImportPlan(tuple(to_insert), tuple(skipped))
