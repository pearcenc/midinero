"""Pure HELOC derivations (feature #0175).

A home-equity line of credit is both a debt and a source of available credit,
and midinero deliberately keeps the two apart:

* **Balance is a ledger fact.** ``opening_balance + sum(entries)``, carrying the
  *same* signed convention as a credit card — debt is negative, a draw is
  negative, a payment is positive, and an overpayment is a positive account
  credit. Nothing in this module rewrites it, and no shared balance path
  (accounts list, sidebar, ledger running balance, net-worth totals, the
  ``agent_reporting`` views) ever shows anything but that signed value.
* **Credit limit and annual rate are account terms**, stored on ``accounts``.
* **Payment, payoff, interest and fee figures are dated lender snapshots**
  (``heloc_snapshots``) — facts *as of a stated date*, never recomputed here.
* **Availability and utilization are derivations** — this module, and only this
  module.

A positive "amount owed" therefore exists **only** as a named derivation
(:func:`amount_owed`), which the UI must label "Amount owed". It is never the
account's balance and never replaces it in shared account data.

Per ``docs/testing.md`` this is a *derivation module*: pure functions of their
inputs, no I/O, ``Decimal`` money throughout, and 100% line coverage in
``tests/test_heloc.py``.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from app.money import round_money

__all__ = [
    "LENDER_DATE_FLOOR",
    "SNAPSHOT_STALE_AFTER_DAYS",
    "ZERO",
    "account_credit",
    "amount_owed",
    "available_credit",
    "is_snapshot_stale",
    "normalize_lender_date",
    "utilization",
]

ZERO = Decimal("0")

# Lender exports and account-details pages use a sentinel date to mean "no such
# obligation" — the observed HELOC export writes ``01/01/1900`` for a payoff
# date that does not exist. Any lender-reported date at or before this floor is
# a sentinel, not an obligation: midinero stores it as absent rather than as a
# real (and wildly overdue) date. The floor is the Unix epoch, comfortably after
# every sentinel encountered and before any date a live facility could carry.
LENDER_DATE_FLOOR = date(1970, 1, 1)

# A lender snapshot older than this many days is marked stale in the UI. HELOC
# lenders publish these figures on a monthly statement cycle, so 45 days is
# "you have missed a statement" — deterministic, and long enough that a
# freshly-entered snapshot is never marked stale mid-cycle.
SNAPSHOT_STALE_AFTER_DAYS = 45

# Utilization is reported as a percentage rounded to three decimal places, the
# same quantum ``app/money.py`` uses for its derived percentages. The rounding
# mode is stated explicitly (rather than left to the decimal context) because
# the ``agent_reporting`` SQL twin uses PostgreSQL ``round()``, which rounds
# half away from zero — the two must not drift.
_PERCENT_QUANTUM = Decimal("0.001")


def normalize_lender_date(value: date | None) -> date | None:
    """A lender-reported date, with sentinel values normalized to ``None``.

    ``None`` stays ``None``; a date at or before :data:`LENDER_DATE_FLOOR`
    (notably the observed ``1900-01-01`` payoff sentinel) becomes ``None`` so it
    can never surface as an overdue obligation. Every other date passes through
    unchanged.
    """
    if value is None or value <= LENDER_DATE_FLOOR:
        return None
    return value


def amount_owed(balance: Decimal) -> Decimal:
    """The positive debt outstanding: ``max(0, -balance)``.

    This is the *only* place a HELOC's debt becomes a positive number, and the
    UI must label it "Amount owed". A zero or positive balance (the account is
    square, or carries an overpayment credit) owes nothing, so the floor is a
    genuine zero rather than a negative "you are owed" figure — see
    :func:`account_credit` for that half.
    """
    owed = -balance
    return round_money(owed if owed > ZERO else ZERO)


def account_credit(balance: Decimal) -> Decimal:
    """The positive overpayment credit on the facility: ``max(0, balance)``.

    The complement of :func:`amount_owed`: an overpaid HELOC has a positive
    signed balance, which the zero-floor of ``amount_owed`` would otherwise
    hide. Exactly one of the two is non-zero (both are zero at a zero balance).
    """
    return round_money(balance if balance > ZERO else ZERO)


def available_credit(credit_limit: Decimal | None, balance: Decimal) -> Decimal | None:
    """Credit limit minus the derived :func:`amount_owed`, or ``None``.

    ``None`` when no credit limit is recorded — midinero does not guess a
    facility's line. The result is deliberately *not* floored at zero: a HELOC
    drawn beyond its limit reports negative availability rather than a
    reassuring zero. An overpaid facility reports exactly the credit limit,
    because :func:`amount_owed` is zero there — midinero does not claim the
    lender will lend the overpayment back on top of the line.
    """
    if credit_limit is None:
        return None
    return round_money(credit_limit - amount_owed(balance))


def utilization(credit_limit: Decimal | None, balance: Decimal) -> Decimal | None:
    """Percent of the line drawn: ``amount_owed / credit_limit * 100``.

    Rounded to three decimal places. ``None`` when the limit is absent or zero —
    a zero-limit facility has no meaningful utilization, and midinero reports
    that as unavailable rather than as ``0``, ``100`` or an infinity. Over-limit
    debt exceeds 100; a zero balance or an account credit is ``0``.
    """
    if credit_limit is None or credit_limit == ZERO:
        return None
    return (amount_owed(balance) / credit_limit * Decimal("100")).quantize(
        _PERCENT_QUANTUM, rounding=ROUND_HALF_UP
    )


def is_snapshot_stale(as_of: date | None, today: date) -> bool:
    """Whether a lender snapshot dated *as_of* is stale as of *today*.

    The rule is deterministic and documented: a snapshot is stale once it is
    more than :data:`SNAPSHOT_STALE_AFTER_DAYS` days old. A missing snapshot is
    not "stale" (there is nothing to distrust — the UI reports it as absent),
    and a future-dated snapshot is not stale either.
    """
    if as_of is None:
        return False
    return as_of < today - timedelta(days=SNAPSHOT_STALE_AFTER_DAYS)
