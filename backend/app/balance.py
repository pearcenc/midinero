"""Pure running-balance derivation.

A running balance is the cumulative sum of ledger amounts in row order, anchored
on the account's client-side opening balance (the balance just before its
earliest stored entry). It is a pure function of a sequence of amounts and a
starting value — no I/O — so it is trivially testable and tested to 100% line
coverage in ``tests/test_balance.py``.

AC.5: the MVP ledger's ``running_balance`` is the cumulative change across the
loaded entries from the account's opening balance (default $0 for manual-only
accounts). ``running_balances`` is what the service uses to compute each row's
running total, and ``attach_balances`` composes it over a page of ledger rows.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Protocol

__all__ = ["attach_balances", "running_balances"]


def running_balances(amounts: Sequence[Decimal], start: Decimal) -> list[Decimal]:
    """Return the running totals after each amount, beginning from *start*.

    The i-th result is ``start + amounts[0] + ... + amounts[i]``.
    """
    running = start
    result: list[Decimal] = []
    for amount in amounts:
        running = running + amount
        result.append(running)
    return result


class _HasAmount(Protocol):
    """Anything with a monetary ``amount`` attribute (e.g. a ledger row)."""

    amount: Decimal


def attach_balances(entries: Sequence[_HasAmount], start: Decimal) -> list[Decimal]:
    """Compute the per-entry running balance for a page of ledger rows."""
    return running_balances([entry.amount for entry in entries], start)
