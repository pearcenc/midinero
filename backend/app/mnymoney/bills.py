"""Scheduled bills and deposits, as Money's Bills summary shows them.

A self-contained implementation of the ``build`` view. This is the "what am I
committed to pay" view: amount, frequency and payee come from the current
instance rather than the series head (see ``app.mnymoney.schema``).
"""

from __future__ import annotations

import datetime
from typing import Any

from app.mnymoney.schema import money_label
from app.mnymoney.tables import MoneyBook, money


def build(book: MoneyBook, asof: datetime.date | None = None) -> list[dict[str, Any]]:
    """The live scheduled series: one row per open, not-yet-ended series."""
    asof = asof or datetime.date.today()
    hist_last = _last_posted(book)
    rows: list[dict[str, Any]] = []

    for s in book.bill_series():
        head, tpl = s["head_row"], s["tpl"]
        if not s["open"]:
            continue  # instances used up
        if s["end"] and s["end"] < asof:
            continue  # past its end date
        account_handle = tpl.get("hacct", "")
        if book.is_watch_account(account_handle):
            continue
        amt = money(tpl.get("amt"))
        if not amt:
            continue
        last = hist_last.get(s["head"])
        rows.append(
            {
                "hbill": s["head"],
                "kind": "deposit" if amt > 0 else "bill",
                "payee": book.payee(tpl.get("lHpay", "")),
                "amount": round(amt, 2),
                "frequency": money_label(
                    s["inst"].get("frq"), s["inst"].get("cFrqInst")
                ),
                "next_due": s["due"].isoformat() if s["due"] else "",
                "overdue_days": (
                    (asof - s["due"]).days if s["due"] and s["due"] < asof else ""
                ),
                "last_posted": last.isoformat() if last else "",
                "account": book.account(account_handle),
                "category": book.category(tpl.get("hcat", "")),
                "iinst": s["iinst"],
                "due_projected": "yes" if s["projected"] else "",
                "head_amount": round(money(book.by_htrn(head["lHtrn"]).get("amt")), 2),
                "memo": tpl.get("mMemo", ""),
            }
        )

    rows.sort(
        key=lambda r: (r["kind"], r["amount"] if r["kind"] == "bill" else -r["amount"])
    )
    return rows


def _last_posted(book: MoneyBook) -> dict[str, datetime.date]:
    """series head -> date of its most recent real posting (money that moved)."""
    return {str(h): rows[-1][0] for h, rows in book.bill_history().items() if rows}
