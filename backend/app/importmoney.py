"""Import-from-MS-Money boundary + pure helpers (Phase 4).

The backend runs a **self-contained** MS Money parser (``app.mnymoney``) to turn
an uploaded ``.mny`` into the live scheduled
series it contains. Only this module touches that parser; everything above it
(services/API) goes through :func:`parse_money`, which is the seam the tests
mock.

Password handling (Model B): the caller supplies the password per request. It
reaches the JVM **only** through the ``MNYPW`` environment variable that
:func:`app.mnymoney.export.run` forwards to the Java subprocess — never argv,
never logs, and never returned. We set ``MNYPW`` on the server process env for
the single export call and remove it immediately afterwards so it is not
retained (safe for the single-user local app; two overlapping parses would
share the transient env slot).

The pure helpers (:func:`frequency_key_for_label`, :func:`normalize_row`,
:func:`build_account_summaries`) are unit-tested without a database or a JVM
(``docs/testing.md`` doctrine).
"""

from __future__ import annotations

import os
import tempfile
from collections import OrderedDict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from app import clock
from app.mnymoney import bills as mny_bills
from app.mnymoney import export as mny_export
from app.mnymoney.tables import MoneyBook, parse_date

# A series is "long unpaid" when it has never posted or has not posted in this
# many days while still scheduled. Surfaced as informational in the preview,
# never as an error.
LONG_UNPAID_DAYS = 730

# Money's frequency wording (mnymoney.schema.money_label) -> the app's stable
# frequency key (app.cadence.FREQUENCIES). Unknown labels fail before import.
_FREQUENCY_KEY_BY_LABEL: dict[str, str] = {
    "Only once": "once",
    "Daily": "daily",
    "Weekly": "weekly",
    "Every other week": "biweekly",
    "Twice a month": "semimonthly",
    "Monthly": "monthly",
    "Every other month": "bimonthly",
    "Every three months": "quarterly",
    "Yearly": "yearly",
    "Twice a year": "semiannual",
}


@dataclass(frozen=True)
class MoneySeriesRow:
    """One live scheduled series, normalized to the app's model.

    ``amount`` is the positive magnitude as a Decimal string; the sign is
    implied by ``kind`` (bill negative, deposit positive), matching how the
    rest of the app stores series.
    """

    kind: str
    payee: str
    amount: str
    frequency: str
    frequency_label: str
    next_due: date
    last_posted: date | None
    long_unpaid: bool
    money_account: str


@dataclass(frozen=True)
class MoneyPosting:
    """One real posted transaction from the Money register (issue #0013).

    These are the rows ``MoneyBook.postings()`` returns — real money that
    moved, with the ~3,000 recurring-bill *template* rows masked out (never
    read raw ``TRN``). ``amount`` is a signed Decimal string (bill/outflow
    negative, deposit/inflow positive) already rounded to cents; ``date`` is
    the posted date (the ``+10000-02-28`` empty sentinel becomes ``None`` and
    the posting is dropped — a ledger row needs a real date). ``fitid`` is the
    stable dedup key (``mny:<htrn>``) that makes a re-import idempotent.
    """

    money_account: str
    payee: str  # resolved lHpay, or a sourced non-empty fallback
    memo: str | None
    amount: str
    date: date
    fitid: str
    check_num: str | None
    # Independent Money dimensions; commit maps selected paths to one midinero label.
    source_labels: dict[str, str] = field(default_factory=dict)
    category_parts: tuple[str, ...] = ()


@dataclass(frozen=True)
class MoneyParse:
    """Everything the self-contained parser extracts from one ``.mny`` upload.

    A single decoder run supplies the live schedules, posted register, and
    opening balances. The opening balances come from ``ACCT.amtOpen`` and let the
    commit reproduce the source balances (#0019). Each result excludes source
    accounts flagged as watch accounts.
    """

    series: list[MoneySeriesRow]
    postings: list[MoneyPosting]
    account_openings: dict[str, str] = field(default_factory=dict)
    filename: str | None = None

    def __iter__(self) -> Iterator[Sequence[object]]:
        """Unpack as ``(series, postings)`` for callers that prefer a tuple."""
        yield self.series
        yield self.postings


@dataclass(frozen=True)
class AccountSummary:
    """One distinct Money account and its scheduled bill/deposit counts."""

    name: str
    bill_count: int
    deposit_count: int


def frequency_key_for_label(label: str) -> str:
    """Map Money's frequency wording to the app's stable frequency key."""
    key = _FREQUENCY_KEY_BY_LABEL.get(label)
    if key is None:
        raise ValueError(f"unsupported Money frequency label: {label!r}")
    return key


def normalize_row(row: dict[str, object], asof: date) -> MoneySeriesRow:
    """Convert one ``bills.build()`` row into a :class:`MoneySeriesRow`.

    ``row`` is a decoded bills row: signed ``amount`` (deposit positive, bill
    negative) already rounded to 2 decimals, a Money frequency label, and a
    ``next_due``/``last_posted`` ISO date or empty string.
    """
    amt = Decimal(str(row["amount"]))
    kind = "deposit" if amt > 0 else "bill"
    next_due = parse_date(row.get("next_due"))
    if next_due is None:
        raise ValueError(f'series "{row.get("payee")}" has no next due date')
    payee = str(row.get("payee") or "").strip()
    if not payee:
        raise ValueError("a series has an empty payee; refusing to import it")
    label = str(row.get("frequency") or "Monthly")
    last_posted = parse_date(row.get("last_posted"))
    if last_posted is None:
        long_unpaid = True
    else:
        long_unpaid = (asof - last_posted).days > LONG_UNPAID_DAYS
    return MoneySeriesRow(
        kind=kind,
        payee=payee,
        amount=str(abs(amt)),
        frequency=frequency_key_for_label(label),
        frequency_label=label,
        next_due=next_due,
        last_posted=last_posted,
        long_unpaid=long_unpaid,
        money_account=str(row.get("account") or ""),
    )


def build_account_summaries(rows: list[MoneySeriesRow]) -> list[AccountSummary]:
    """Distinct Money accounts with per-account bill/deposit counts.

    One entry per unique Money account, in first-seen order.
    """
    counts: OrderedDict[str, list[int]] = OrderedDict()
    for r in rows:
        bucket = counts.setdefault(r.money_account, [0, 0])
        bucket[0 if r.kind == "bill" else 1] += 1
    return [
        AccountSummary(name=name, bill_count=bucket[0], deposit_count=bucket[1])
        for name, bucket in counts.items()
    ]


def infer_account_kind(name: str) -> str:
    """Best-effort app account kind for a Money account, defaulting to checking.

    The schedule import only carries account *names*, never Money's account
    kind, and a recurring series must target a bank (checking/savings) account
    — so a newly created app account is always bank-type. The name drives a
    savings-vs-checking guess where it is obvious; everything else lands on
    ``checking``.
    """
    low = name.lower()
    if "saving" in low:
        return "savings"
    return "checking"


def parse_money(data: bytes, password: str) -> list[MoneySeriesRow]:
    """Parse an uploaded ``.mny`` into its live scheduled series.

    Use :func:`parse_money_all` when the posted register is also needed.
    """
    return parse_money_all(data, password).series


def parse_money_all(data: bytes, password: str) -> MoneyParse:
    """Run the self-contained parser over uploaded ``.mny`` bytes.

    Writes the upload to a temp dir, decrypts + dumps it via the JVM once,
    loads a ``MoneyBook`` from the dumped CSVs, and derives both the live
    scheduled series and posted register. The single export feeds both
    derivations before the temporary directory is removed.

    Raises ``ValueError`` on a bad/absent password or an unparseable file
    (message never echoes the password) and on an unmappable frequency.
    """
    if not password:
        raise ValueError("a password is required to decrypt the .mny file")
    with tempfile.TemporaryDirectory() as tmp:
        tmp_root = Path(tmp)
        mny_path = tmp_root / "upload.mny"
        mny_path.write_bytes(data)
        tables_dir = tmp_root / "tables"
        tables_dir.mkdir(parents=True)

        os.environ["MNYPW"] = password
        try:
            try:
                mny_export.run(mny_path, tables_dir, quiet=True)
            except mny_export.DecoderError as exc:
                # The decoder itself is missing, unreachable, or does not match
                # its pinned digests (#0213). That is an operator problem, not a
                # bad password, so it says so rather than blaming the file.
                raise ValueError(f"the MS Money decoder is unavailable: {exc}") from exc
            except SystemExit as exc:
                # export.run sys.exit()s on decrypt/dump failure. Raise a
                # generic error that never surfaces the dump output.
                raise ValueError(
                    "could not parse the .mny file (wrong password or corrupt file?)"
                ) from exc
        finally:
            os.environ.pop("MNYPW", None)

        book = MoneyBook(str(tables_dir))
        return MoneyParse(
            series=[normalize_row(r, clock.today()) for r in mny_bills.build(book)],
            postings=parse_register_postings(book),
            account_openings=build_account_openings(book),
        )


def parse_money_amount(value: object) -> str:
    """Money ``TRN.amt`` -> a signed, rounded-to-cents Decimal string.

    Money writes the raw amount as a plain string (e.g. ``"-40.9600"``); a
    leading Unicode minus is normalised and the result is quantized to cents,
    matching the app's "money is always Decimal, rounded like money" rule.
    Unparsable/absent input degrades to ``"0.00"`` (never raises), so one bad
    row cannot abort the whole register import.
    """
    if value is None:
        return "0.00"
    raw = str(value).strip().replace("\u2212", "-")
    try:
        amt = Decimal(raw)
    except Exception:
        return "0.00"
    return str(amt.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def money_fitid(htrn: object) -> str:
    """Stable dedup key for an imported Money posting.

    The Money ``htrn`` handle is stable across re-exports of the same file, so
    ``"mny:<htrn>"`` is the idempotency key inserted into ``ledger_entries.fitid``
    (the same partial-unique column the bank import dedups on). The ``mny:``
    prefix keeps it disjoint from OFX fitids.
    """
    return f"mny:{str(htrn or '').strip()}"


def resolve_posting_payee(payee: str, memo: str, money_account: str) -> str:
    """A non-empty ledger payee for a posting.

    The postings' ``lHpay`` resolves to a real name for almost every row, but
    ~52 units in the real file have no payee handle at all (they are transfers /
    zero-amount income). ``ledger_entries.payee`` is non-null and the ledger UI
    requires a readable value, so fall back to the memo text, then to the Money
    account name. The resolved value is what matching sees; rows without a real
    payee simply do not auto-match.
    """
    if payee:
        return payee
    if memo:
        return memo
    return money_account or "(unknown)"


def build_account_openings(book: MoneyBook) -> dict[str, str]:
    """Money account name -> its ``ACCT.amtOpen`` as a cents Decimal string.

    The file's official ending balance for an account is Money's
    ``ACCT.amtOpen`` (opening balance) plus the posted-register sum. Surfacing
    ``amtOpen`` (issue #0019) lets the commit anchor each imported account's
    ``opening_balance`` so the app reproduces that ending balance.
    """
    return {
        name: parse_money_amount(raw) for name, raw in book.account_openings().items()
    }


def build_posting_summaries(
    postings: list[MoneyPosting],
) -> OrderedDict[str, int]:
    """Account name -> number of real postings, in first-seen order.

    Feeds the wizard's per-account register counts (shown alongside the
    scheduled bill/deposit counts) so the user sees the history a commit will
    bring in before committing.
    """
    counts: OrderedDict[str, int] = OrderedDict()
    for p in postings:
        counts[p.money_account] = counts.get(p.money_account, 0) + 1
    return counts


def parse_register_postings(book: MoneyBook) -> list[MoneyPosting]:
    """Normalize ``book.postings()`` (real transactions) into ledger postings.

    ``book.postings()`` already masks the recurring-bill template rows
    (``grftt & 0x200000``) — never read raw ``book.trn`` here. Each posting
    resolves its Money account and ``lHpay`` payee, keeps the signed amount
    (bill negative, deposit positive), and drops any posting without a real
    date (the ``+10000-02-28T00:00`` empty sentinel parses to ``None`` — a
    ledger row needs a real date). Postings are ordered by ``(date, fitid)``
    for deterministic commits. Each posted split leg maps to its own ledger
    row. Accounts flagged as watch accounts are excluded.
    """
    out: list[MoneyPosting] = []
    for t in book.postings():
        posted = parse_date(t.get("dt"))
        account_handle = t.get("hacct", "")
        if posted is None or book.is_watch_account(account_handle):
            continue
        money_account = book.account(account_handle)
        memo = (t.get("mMemo") or "").strip()
        payee = book.payee(t.get("lHpay", ""))
        check_num = (t.get("szId") or "").strip() or None
        out.append(
            MoneyPosting(
                money_account=money_account,
                payee=resolve_posting_payee(payee, memo, money_account),
                memo=memo or None,
                amount=parse_money_amount(t.get("amt")),
                date=posted,
                fitid=money_fitid(t.get("htrn")),
                check_num=check_num,
                source_labels=book.source_labels(t),
                category_parts=book.category_parts(t.get("hcat", "")),
            )
        )
    out.sort(key=lambda p: (p.date, p.fitid))
    return out


def cleared_is_mapped(trn_cs: object) -> bool:
    """Whether a Money ``TRN.cs`` value maps to an app/populated value.

    Midinero has no per-entry cleared flag. Reconciliation is represented by
    links the user accepts.
    """
    del trn_cs  # the value is irrelevant: we never consume it
    return False


def posting_marks_occurrence_entered(posting_date: date, due_date: date) -> bool:
    """Whether an imported posting matching an occurrence's due date marks it
    ``entered``.

    Always ``False`` by decision: the register import records *history*
    (``source=imported``) and deliberately does not auto-enter occurrences. The
    occurrence ``entered`` state stays user-confirmed via the Phase-5/6
    accept flow, which is what populates Last paid truthfully. Kept as a pure
    predicate so the decision is explicit and unit-tested.
    """
    del posting_date, due_date
    return False


def native_label_plan(
    postings: Sequence[MoneyPosting],
) -> tuple[dict[str, str | None], list[str]]:
    """Suggest flat labels; require explicit choices for depth/name conflicts (#0392)."""
    paths: dict[str, tuple[str, ...]] = {}
    defaults: dict[str, str | None] = {}
    conflicts: set[str] = set()
    targets: dict[str, list[str]] = {}
    for posting in postings:
        if not posting.category_parts:
            continue
        path = posting.category_parts
        source = "category:" + ":".join(path)
        if source in paths and paths[source] != path:
            raise ValueError(
                "Money category paths share an ambiguous source key; "
                "rename the categories in the source file before importing"
            )
        if source in paths:
            continue
        paths[source] = path
        parts = path[1:] if path[0] in ("EXPENSE", "INCOME") else path
        if not 1 <= len(parts) <= 2 or any(not part.strip() for part in parts):
            defaults[source] = None
            conflicts.add(source)
            continue
        target = "-".join(parts).strip()
        defaults[source] = target
        targets.setdefault(target.lower(), []).append(source)
    for sources in targets.values():
        if len(sources) > 1:
            conflicts.update(sources)
    return defaults, sorted(conflicts)
