"""Load the exported MS Money tables and resolve integer handles to names.

A self-contained table loader named :class:`MoneyBook`. Reads the CSVs the JVM
dumper writes and resolves Money's
integer handles to human names.
"""

from __future__ import annotations

import collections
import csv
import datetime
from pathlib import Path
from typing import Any, TypedDict

from app.mnymoney.schema import (
    FOREVER_YEAR,
    NULL_DATE,
    is_template,
    series_open,
    step_date,
)

type Row = dict[str, str]


class SeriesEntry(TypedDict):
    """One scheduled series, resolved the way Money resolves it.

    ``open`` mirrors ``schema.series_open``: the series still has scheduled
    instances left to pay. ``inst`` is the resolved current instance and
    ``due`` its (possibly projected) next due date.
    """

    head: str
    head_row: Row
    inst: Row
    iinst: str
    tpl: Row
    projected: bool
    due: datetime.date | None
    end: datetime.date | None
    open: bool


class MoneyBook:
    """The dumped tables, with lookups built."""

    def __init__(self, tables_dir: str | Path) -> None:
        self.dir = Path(tables_dir)
        if not (self.dir / "TRN.csv").exists():
            raise ValueError(f"no TRN.csv in {self.dir} — run the .mny dump first")
        accounts = self.load("ACCT")
        self.accounts: dict[str, str] = {r["hacct"]: r["szFull"] for r in accounts}
        self._watch_accounts = {
            r["hacct"]
            for r in accounts
            if (r.get("fWatch") or "").strip().lower() in {"true", "1", "-1"}
        }
        self.payees: dict[str, str] = {r["hpay"]: r["szFull"] for r in self.load("PAY")}
        self._cats: dict[str, Row] = {r["hcat"]: r for r in self.load("CAT")}
        self._catpath: dict[str, str] = {}
        self.trn: list[Row] = self.load("TRN")
        self._by_htrn: dict[str, Row] | None = None
        self._series: list[SeriesEntry] | None = None
        self._hist: dict[str, list[tuple[datetime.date, float]]] | None = None
        self._open: dict[str, str] | None = None

    def load(self, name: str) -> list[Row]:
        p = self.dir / f"{name}.csv"
        if not p.exists():
            return []
        with open(p, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    # -- lookups ------------------------------------------------------------

    def account(self, hacct: str) -> str:
        return self.accounts.get(hacct, f"<acct {hacct}>" if hacct else "")

    def is_watch_account(self, hacct: str) -> bool:
        return hacct in self._watch_accounts

    def account_openings(self) -> dict[str, str]:
        """Account name -> ``ACCT.amtOpen`` (its official opening balance).

        Money's own ending balance for an account is ``amtOpen + posted-register
        sum``. Surfacing ``amtOpen`` (issue #0019) lets the import anchor each
        created account's ``opening_balance`` so the app reproduces the file's
        ending balance. Values are the raw string; the app parses them to Decimal.
        """
        if self._open is None:
            self._open = {
                self.account(r["hacct"]): r.get("amtOpen", "") or ""
                for r in self.load("ACCT")
                if not self.is_watch_account(r["hacct"])
            }
        return self._open

    def payee(self, hpay: str) -> str:
        # NB: the payee handle on TRN is lHpay, not hpay.
        return self.payees.get(hpay, "")

    def category(self, hcat: str) -> str:
        """Full colon-delimited path, e.g. 'EXPENSE:Auto:Gasoline'."""
        if hcat in self._catpath:
            return self._catpath[hcat]
        seen: set[str] = set()
        parts: list[str] = []
        cur: str = hcat
        while cur and cur not in ("-1", "0") and cur in self._cats and cur not in seen:
            seen.add(cur)
            parts.append(self._cats[cur]["szFull"])
            cur = self._cats[cur].get("hcatParent", "")
        path = ":".join(reversed(parts))
        self._catpath[hcat] = path
        return path

    def category_parts(self, hcat: str) -> tuple[str, ...]:
        """Native CAT names, preserving punctuation and hierarchy boundaries (#0392)."""
        parts: list[str] = []
        seen: set[str] = set()
        while hcat and hcat not in ("-1", "0"):
            if hcat in seen:
                raise ValueError(
                    "Money category hierarchy contains a cycle; repair the source file"
                )
            seen.add(hcat)
            row = self._cats.get(hcat)
            if row is None:
                if parts:
                    raise ValueError(
                        "Money category parent is missing; repair the source file"
                    )
                break
            parts.append(row["szFull"])
            hcat = row.get("hcatParent", "")
        return tuple(reversed(parts))

    def by_htrn(self, htrn: str) -> Row:
        if self._by_htrn is None:
            self._by_htrn = {t["htrn"]: t for t in self.trn}
        return self._by_htrn.get(htrn, {})

    def source_labels(self, row: Row) -> dict[str, str]:
        """Resolve Money's independent category and classification handles (#0390)."""
        return {
            dimension: path
            for dimension, column in (
                ("category", "hcat"),
                ("classification1", "lHcls1"),
                ("classification2", "lHcls2"),
            )
            if (path := self.category(row.get(column, "")))
        }

    # -- row sets -----------------------------------------------------------

    def postings(self) -> list[Row]:
        """Real transactions only (excludes recurring-bill templates)."""
        return [t for t in self.trn if not is_template(t.get("grftt"))]

    def templates(self) -> list[Row]:
        return [t for t in self.trn if is_template(t.get("grftt"))]

    def split_parents(self) -> dict[str, str]:
        """child htrn -> parent htrn (TRN_SPLIT is htrn, htrnParent, iSplit)."""
        return {s["htrn"]: s["htrnParent"] for s in self.load("TRN_SPLIT")}

    # -- scheduled series ---------------------------------------------------

    def bill_history(self) -> dict[str, list[tuple[datetime.date, float]]]:
        """series head handle -> sorted [(date, amount)] of real postings."""
        if self._hist is not None:
            return self._hist
        hist: dict[str, list[tuple[datetime.date, float]]] = collections.defaultdict(
            list
        )
        for t in self.postings():
            h = t.get("hbillHead", "")
            if h in ("", "-1", "0"):
                continue
            d = parse_date(t.get("dt"))
            if d:
                hist[h].append((d, money(t.get("amt"))))
        for v in hist.values():
            v.sort()
        self._hist = dict(hist)
        return dict(hist)

    def bill_series(self) -> list[SeriesEntry]:
        """One entry per scheduled series, resolved the way Money resolves it.

        BILL is one row per instance; the head is frozen at creation, so the
        amount/frequency/payee Money shows live on the instance named by
        ``head.iinstNextUnpaid`` — and when that instance is not materialised
        yet, on the highest one that has, carried forward. (See
        ``app.mnymoney.schema``.)
        """
        if self._series is not None:
            return self._series

        groups: dict[str, list[Row]] = collections.defaultdict(list)
        for r in self.load("BILL"):
            groups[r["hbillHead"]].append(r)

        out: list[SeriesEntry] = []
        for head_handle, rows in groups.items():
            head = next((r for r in rows if r["hbill"] == r["hbillHead"]), None)
            if head is None:
                continue
            want = head.get("iinstNextUnpaid", "")
            inst = next((r for r in rows if r["iinst"] == want), None)
            projected = inst is None
            if projected:
                cur = max(rows, key=lambda r: _int(r.get("iinst")))
            else:
                assert inst is not None
                cur = inst
            due = parse_date(cur.get("dt"))
            if projected:
                gap = _int(want) - _int(cur.get("iinst"))
                due = step_date(due, cur.get("frq"), cur.get("cFrqInst"), gap)
            end = parse_date(head.get("dtMax"))
            if head.get("dtMax", "").startswith(FOREVER_YEAR):
                end = None
            out.append(
                {
                    "head": head_handle,
                    "head_row": head,
                    "inst": cur,
                    "iinst": cur.get("iinst", ""),
                    "tpl": self.by_htrn(cur["lHtrn"]),
                    "projected": projected,
                    "due": due,
                    "end": end,
                    "open": series_open(head),
                }
            )
        self._series = out
        return out


def parse_date(s: Any) -> datetime.date | None:
    """Money's empty-date sentinel and blanks both become None."""
    if not s or s == NULL_DATE or str(s)[:1] != "2":
        return None
    try:
        return datetime.date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def money(s: Any) -> float:
    try:
        return float(s or 0)
    except TypeError, ValueError:
        return 0.0


def _int(s: Any) -> int:
    try:
        return int(s)
    except TypeError, ValueError:
        return -1
