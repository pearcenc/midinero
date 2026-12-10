"""Pure ledger helpers.

Small derivations describing how a ledger entry is displayed and how running
balances attach to a page of entries. Pure functions of their inputs — no I/O —
tested to 100% line coverage in ``tests/test_ledger.py``.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Protocol

from app.balance import running_balances

__all__ = ["attach_balances", "entry_status", "match_state"]

MATCH_MATCHED = "matched"
MATCH_CAN_MATCH = "can_match"
MATCH_NO_MATCH = "no_match"

STATUS_MANUAL = "manual"
STATUS_IMPORTED = "imported"
STATUS_IMPORTED_EDITED = "imported_edited"
STATUS_MONEY_IMPORTED = "money_imported"
STATUS_MONEY_IMPORTED_EDITED = "money_imported_edited"


def entry_status(source: str, has_override: bool) -> str:
    """Derive a row's display status from its source and override presence.

    * ``manual`` rows are always ``manual``;
    * ``imported`` rows are ``imported`` unless they have an override snapshot
      (i.e. were edited after import), in which case ``imported_edited``.
    * ``money_imported`` rows are ``money_imported`` unless they were edited
      (override present), in which case ``money_imported_edited``. Money rows
      keep their distinct source so they are labelled and never auto-matched.
    """
    if source == "imported":
        return STATUS_IMPORTED_EDITED if has_override else STATUS_IMPORTED
    if source == "money_imported":
        return STATUS_MONEY_IMPORTED_EDITED if has_override else STATUS_MONEY_IMPORTED
    return STATUS_MANUAL


def match_state(source: str, accepted: bool) -> str:
    """Derive a ledger row's match affordance from its source and match status.

    A three-state model (issue #0021) — exactly one of ``matched``,
    ``can_match``, or ``no_match``:

    * ``matched`` — the entry has an **accepted** link to a scheduled
      occurrence (renders the "matched" indicator, no button).
    * ``can_match`` — a QFX/OFX ``imported`` row that is **not yet**
      accepted (renders the "Match to bill" button; persists until matched
      or deleted — there is no automatic expiry).
    * ``no_match`` — not matchable: ``money_imported`` (Money history is
      imported as-is and never offered a match) and ``manual`` rows.

    ``source`` is the row's DB source (``manual`` / ``imported`` /
    ``money_imported``); ``accepted`` is whether the row's reconciliation
    link is accepted.
    """
    if accepted:
        return MATCH_MATCHED
    if source == "imported":
        return MATCH_CAN_MATCH
    return MATCH_NO_MATCH


class _HasAmount(Protocol):
    """Anything with a monetary ``amount`` attribute (e.g. a ledger row)."""

    amount: Decimal


def attach_balances(entries: Sequence[_HasAmount], start: Decimal) -> list[Decimal]:
    """Per-entry running balance for a page, composing ``running_balances``."""
    return running_balances([entry.amount for entry in entries], start)
