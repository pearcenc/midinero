"""MS Money (MSISAM) schema constants and decoders.

A self-contained implementation of the schema subset used by the app parser.

Everything in here was derived empirically from an MS Money export
and cross-checked against posted transaction history. The Money file format is
undocumented — these values are the *decoders*, not documentation.
"""

from __future__ import annotations

import calendar
import datetime
from collections.abc import Mapping

# Money writes this sentinel instead of NULL for empty date columns.
NULL_DATE = "+10000-02-28T00:00"

# "no end date" on a recurring series.
FOREVER_YEAR = "2200"

# ---------------------------------------------------------------------------
# TRN.grftt -- transaction type bitfield
# ---------------------------------------------------------------------------
# Roughly a quarter of TRN rows are recurring-bill *templates*, not money that
# moved. Any sum/count/date-range over TRN that does not mask them out is wrong.
TT_SCHEDULED = 0x200000  # row is a bill/deposit template (referenced by BILL.lHtrn)


def is_template(grftt: str | None) -> bool:
    """True if a TRN row is a schedule template rather than a real posting."""
    try:
        return bool(int(grftt or 0) & TT_SCHEDULED)
    except TypeError, ValueError:
        return False


# ---------------------------------------------------------------------------
# BILL is one row per INSTANCE, not one row per series
# ---------------------------------------------------------------------------
BILL_UNLIMITED = "-1"


def series_open(head_row: Mapping[str, str]) -> bool:
    """True if this series still has scheduled instances left to pay."""
    cap = str(head_row.get("cInstMax", BILL_UNLIMITED) or BILL_UNLIMITED)
    if cap == BILL_UNLIMITED:
        return True
    try:
        return int(head_row.get("iinstNextUnpaid") or 0) < int(cap)
    except TypeError, ValueError:
        return True


# ---------------------------------------------------------------------------
# BILL.frq / BILL.cFrqInst -- recurrence
# ---------------------------------------------------------------------------
# frq names the period UNIT; cFrqInst is instances *per* unit, so it divides.
FRQ_ONE_TIME = "0"
FRQ_DAYS: dict[str, float] = {"1": 1.0, "2": 7.0, "3": 30.44, "4": 91.31, "5": 365.25}
FRQ_UNIT: dict[str, str] = {
    "1": "day",
    "2": "week",
    "3": "month",
    "4": "quarter",
    "5": "year",
}
_PLAIN: dict[str, str] = {
    "day": "daily",
    "week": "weekly",
    "month": "monthly",
    "quarter": "quarterly",
    "year": "yearly",
}


def _per(cfrqinst: str | None) -> float:
    try:
        return float(cfrqinst or 1)
    except TypeError, ValueError:
        return 1.0


def cadence(frq: str | None, cfrqinst: str | None) -> tuple[str, float | None]:
    """``(label, period_in_days)`` for a BILL row; period is None for one-time."""
    frq = str(frq or "")
    if frq == FRQ_ONE_TIME:
        return "one-time", None
    base = FRQ_DAYS.get(frq)
    per = _per(cfrqinst)
    if not base or per == 0:
        return f"frq={frq}/{cfrqinst}", None
    unit = FRQ_UNIT[frq]
    if per == 1:
        label = _PLAIN[unit]
    elif per < 1:
        label = f"every {round(1 / per)} {unit}s"
    else:
        label = f"{round(per)}x per {unit}"
    return label, base / per


# Money's own wording, so the output can be diffed against Money's Bills summary.
_MONEY_LABELS: dict[tuple[str, float], str] = {
    ("1", 1.0): "Daily",
    ("2", 1.0): "Weekly",
    ("2", 0.5): "Every other week",
    ("3", 1.0): "Monthly",
    ("3", 2.0): "Twice a month",
    ("3", 0.5): "Every other month",
    ("4", 1.0): "Every three months",
    ("5", 1.0): "Yearly",
    ("5", 2.0): "Twice a year",
}


def money_label(frq: str | None, cfrqinst: str | None) -> str:
    """Frequency in Money's Bills-summary wording."""
    frq = str(frq or "")
    if frq == FRQ_ONE_TIME:
        return "Only once"
    per = _per(cfrqinst)
    known = _MONEY_LABELS.get((frq, per))
    if known:
        return known
    label, _ = cadence(frq, cfrqinst)
    return label.capitalize()


def add_months(d: datetime.date, n: int) -> datetime.date:
    """Calendar-month arithmetic, clamped to the end of a short month."""
    month = d.month - 1 + n
    year = d.year + month // 12
    month = month % 12 + 1
    return datetime.date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def step_date(
    d: datetime.date | None, frq: str | None, cfrqinst: str | None, n: int
) -> datetime.date | None:
    """Advance a due date by ``n`` scheduled periods, or None if not derivable."""
    frq = str(frq or "")
    if not d or n <= 0 or frq == FRQ_ONE_TIME or frq not in FRQ_DAYS:
        return d
    per = _per(cfrqinst)
    if per == 1.0 and frq in ("3", "4", "5"):
        months = {"3": 1, "4": 3, "5": 12}[frq]
        return add_months(d, months * n)
    if per == 1.0 and frq in ("1", "2"):
        return d + datetime.timedelta(days=FRQ_DAYS[frq] * n)
    # Sub-month steps (twice a month, every other week) fall back to day-count.
    return d + datetime.timedelta(days=round(FRQ_DAYS[frq] / per * n))
