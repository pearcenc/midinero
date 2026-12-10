"""A fictional household's finances as plain rows (#0421).

:func:`generate` is a pure function of ``(seed, as_of)``: the same inputs give
the same rows, and a different seed gives a different but equally realistic
household. Nothing here touches a database; :mod:`app.demo_db` writes the rows.

The household is two earners over :data:`HISTORY_MONTHS` months ending on
``as_of``. The last month — ``(cutoff, as_of]`` — is held back from the ledger
and returned as QFX statements instead, so importing them is how a user tries
the import flow. The household card's statement also repeats the last days
before the cutoff, to show duplicate detection.

Every name, account number and city is either invented or a merchant (which
AGENTS.md § Safety allows). There are no people in the data at all: accounts are
named by purpose, earners by employer.
"""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from itertools import takewhile

from app import forecast as projection
from app.cadence import add_months, step_date

__all__ = [
    "HISTORY_MONTHS",
    "KNOWN_PAYEES",
    "OVERLAP_ACCOUNT",
    "AccountRow",
    "EntryRow",
    "HelocSnapshotRow",
    "Household",
    "ImportRow",
    "OccurrenceRow",
    "RecurringRow",
    "Statement",
    "TransferRow",
    "balance_through",
    "projected_lows",
    "generate",
    "render_qfx",
]

#: How far back the ledger reaches from ``as_of``.
HISTORY_MONTHS = 36

#: Synthetic identifiers: no bank uses routing number zero, and every account
#: number starts with DEMO, so neither can be mistaken for a real one.
DEMO_ROUTING = "000000000"
DEMO_FID = "9999"

ZERO = Decimal("0.00")
#: Savings starts small and stays small: the sweep in is modest, and the
#: property tax is paid out of it (#0421).
SAVINGS_OPENING = Decimal("5000.00")
CENT = Decimal("0.01")


# ---- rows ------------------------------------------------------------------


@dataclass(frozen=True)
class AccountRow:
    key: str
    name: str
    kind: str  # an AccountKind value
    institution: str
    acct_type: str  # the OFX ACCTTYPE, or "CREDITCARD"
    account_number: str
    routing_number: str | None
    opening_balance: Decimal = ZERO
    statement_close_day: int | None = None
    payment_due_day: int | None = None
    statement_balance: Decimal | None = None
    statement_balance_asof: date | None = None
    credit_limit: Decimal | None = None
    interest_rate: Decimal | None = None


@dataclass(frozen=True)
class EntryRow:
    """One ledger row. ``index`` is its position in :attr:`Household.entries`."""

    index: int
    account: str
    date: date
    amount: Decimal
    payee: str
    memo: str | None
    kind: str  # an EntryKind value
    source: str  # an EntrySource value
    fitid: str | None
    label: str | None
    trntype: str
    check_num: str | None = None
    import_key: int | None = None
    recorded_at: datetime | None = None


@dataclass(frozen=True)
class TransferRow:
    from_entry: int
    to_entry: int


@dataclass(frozen=True)
class RecurringRow:
    key: int
    kind: str  # "bill" | "deposit"
    account: str
    to_account: str | None
    payee: str | None
    amount: Decimal
    frequency: str
    next_date: date
    anchor_day: int | None
    memo: str | None
    active: bool
    label: str | None
    budget_only: bool = False


@dataclass(frozen=True)
class OccurrenceRow:
    item: int
    seq: int
    due_date: date
    status: str  # an OccurrenceStatus value
    scheduled_amount: Decimal | None
    entry: int | None
    link_source: str | None
    link_status: str | None


@dataclass(frozen=True)
class ImportRow:
    key: int
    account: str
    imported_at: datetime
    first_date: date
    last_date: date
    inserted_count: int


@dataclass(frozen=True)
class HelocSnapshotRow:
    account: str
    as_of: date
    amount_due: Decimal
    next_due_date: date
    payoff_amount: Decimal
    payoff_through_date: date
    interest_ytd: Decimal
    interest_prior_year: Decimal
    late_fees: Decimal


@dataclass(frozen=True)
class StatementTxn:
    date: date
    amount: Decimal
    fitid: str
    name: str
    memo: str | None
    trntype: str
    check_num: str | None


@dataclass(frozen=True)
class Statement:
    """One account's companion QFX file: the held-back period, maybe more."""

    account: str
    filename: str
    start: date
    end: date
    transactions: tuple[StatementTxn, ...]
    ledger_balance: Decimal
    #: How many leading transactions are already in the ledger.
    overlap_count: int


@dataclass(frozen=True)
class Household:
    seed: int
    as_of: date
    start: date
    cutoff: date
    home_city: str
    accounts: tuple[AccountRow, ...]
    labels: tuple[str, ...]
    payees: tuple[str, ...]
    entries: tuple[EntryRow, ...]
    transfers: tuple[TransferRow, ...]
    recurring: tuple[RecurringRow, ...]
    occurrences: tuple[OccurrenceRow, ...]
    imports: tuple[ImportRow, ...]
    heloc_snapshots: tuple[HelocSnapshotRow, ...]
    statements: tuple[Statement, ...]


def balance_through(household: Household, account: str, through: date) -> Decimal:
    """An account's ledger balance at the end of *through*."""
    opening = next(a.opening_balance for a in household.accounts if a.key == account)
    return opening + sum(
        (
            e.amount
            for e in household.entries
            if e.account == account and e.date <= through
        ),
        ZERO,
    )


# ---- the catalog -------------------------------------------------------------


@dataclass(frozen=True)
class _Place:
    city: str
    state: str
    electric: str
    gas: str
    water: str


_HOMES = (
    _Place("COLUMBUS", "OH", "AEP Ohio", "Columbia Gas", "City of Columbus Utilities"),
    _Place(
        "RALEIGH", "NC", "Duke Energy", "Dominion Energy", "City of Raleigh Utilities"
    ),
    _Place(
        "MINNEAPOLIS", "MN", "Xcel Energy", "CenterPoint Energy", "Minneapolis Water"
    ),
    _Place("SACRAMENTO", "CA", "SMUD", "PG&E", "City of Sacramento Utilities"),
)
_TRIPS = (("DENVER", "CO"), ("CHICAGO", "IL"), ("SAN DIEGO", "CA"), ("ASHEVILLE", "NC"))


@dataclass(frozen=True)
class _Merchant:
    name: str
    memo: str  # formatted with store, city, state
    label: str


_GROCERS = (
    _Merchant("Kroger", "KROGER #{store} {city} {st}", "Groceries"),
    _Merchant("Trader Joe's", "TRADER JOE S #{store} {city} {st}", "Groceries"),
    _Merchant("Aldi", "ALDI {store} {city} {st}", "Groceries"),
    _Merchant("Whole Foods Market", "WHOLEFDS #{store} {city} {st}", "Groceries"),
)
_COSTCO = _Merchant("Costco", "COSTCO WHSE #{store} {city} {st}", "Groceries")
_DINING = (
    _Merchant("Chipotle", "CHIPOTLE {store} {city} {st}", "Dining"),
    _Merchant("Panera Bread", "PANERA BREAD #{store} {city} {st}", "Dining"),
    _Merchant("Five Guys", "FIVE GUYS {store} {city} {st}", "Dining"),
    _Merchant("Basil Thai Kitchen", "TST* BASIL THAI KITCHEN {city} {st}", "Dining"),
    _Merchant("Firehouse Pizza", "TST* FIREHOUSE PIZZA {city} {st}", "Dining"),
    _Merchant("Copper Pot Diner", "SQ *COPPER POT DINER {city} {st}", "Dining"),
    _Merchant("DoorDash", "DOORDASH*ORDER SAN FRANCISCO CA", "Dining"),
)
_COFFEE = (
    _Merchant("Starbucks", "STARBUCKS STORE {store} {city} {st}", "Coffee"),
    _Merchant("Dunkin'", "DUNKIN #{store} {city} {st}", "Coffee"),
    _Merchant("Ground Floor Coffee", "SQ *GROUND FLOOR COFFEE {city} {st}", "Coffee"),
)
_FUEL = (
    _Merchant("Shell", "SHELL OIL {store} {city} {st}", "Fuel"),
    _Merchant("BP", "BP#{store} {city} {st}", "Fuel"),
    _Merchant("Costco Gas", "COSTCO GAS #{store} {city} {st}", "Fuel"),
)
_PHARMACY = (
    _Merchant("CVS Pharmacy", "CVS/PHARMACY #{store} {city} {st}", "Pharmacy"),
    _Merchant("Walgreens", "WALGREENS #{store} {city} {st}", "Pharmacy"),
)
_HOME = (
    _Merchant(
        "The Home Depot", "THE HOME DEPOT #{store} {city} {st}", "Home Improvement"
    ),
    _Merchant("Lowe's", "LOWES #{store} {city} {st}", "Home Improvement"),
    _Merchant("Ace Hardware", "ACE HDWE {store} {city} {st}", "Home Improvement"),
)
_SHOPPING = (
    _Merchant("Target", "TARGET {store} {city} {st}", "Shopping"),
    _Merchant("Amazon", "AMAZON MKTPL*{code} AMZN.COM/BILL WA", "Shopping"),
)
_GIFTS = (
    _Merchant("Best Buy", "BESTBUY {store} {city} {st}", "Gifts"),
    _Merchant("Macy's", "MACYS {city} {st}", "Gifts"),
    _Merchant("Barnes & Noble", "BARNES & NOBLE #{store} {city} {st}", "Gifts"),
    _Merchant("Etsy", "ETSY.COM BROOKLYN NY", "Gifts"),
    _Merchant("Target", "TARGET {store} {city} {st}", "Gifts"),
    _Merchant("Amazon", "AMAZON MKTPL*{code} AMZN.COM/BILL WA", "Gifts"),
)
_TRIP_DINING = (
    _Merchant("Blue Agave Cantina", "TST* BLUE AGAVE CANTINA {city} {st}", "Dining"),
    _Merchant("Union Station Grill", "SQ *UNION STATION GRILL {city} {st}", "Dining"),
    _Merchant("Starbucks", "STARBUCKS STORE {store} {city} {st}", "Coffee"),
    _Merchant("Harbor Fish House", "TST* HARBOR FISH HOUSE {city} {st}", "Dining"),
)

_AIRLINE = _Merchant("Delta Air Lines", "DELTA AIR LINES ATLANTA GA", "Travel")
_RIDESHARE = _Merchant("Lyft", "LYFT *RIDE {city} {st}", "Travel")
_HOTEL = _Merchant("Hilton", "HILTON GARDEN INN {city} {st}", "Travel")
_CONTRACTOR = _Merchant("Lakeside Cabinet Co", "", "Home Improvement")

#: Employers stand in for the earners, so the data never names a person.
_EMPLOYER_A = "Northwind Analytics"
_EMPLOYER_B = "Brightline Health"
_CHECK_PAYEES = (
    "Riverside Youth Soccer",
    "Lakeview Swim Club",
    "Maple Street Food Pantry",
)

#: Every payee a ledger row can carry, other than a recurring series' own.
KNOWN_PAYEES = frozenset(
    {
        merchant.name
        for group in (_GROCERS, _DINING, _COFFEE, _FUEL, _PHARMACY, _HOME, _SHOPPING)
        for merchant in group
    }
    | {m.name for m in (*_GIFTS, *_TRIP_DINING, _COSTCO, _AIRLINE, _RIDESHARE)}
    | {_HOTEL.name, _CONTRACTOR.name, _EMPLOYER_A, _EMPLOYER_B, *_CHECK_PAYEES}
    | {"Transfer", "Card Payment", "HELOC Advance", "HELOC Payment"}
    | {"Interest Charge", "Interest Payment"}
)

LABELS = (
    "Auto",
    "Coffee",
    "Dining",
    "Fuel",
    "Gifts",
    "Groceries",
    "Home Improvement",
    "Insurance",
    "Investments",
    "Interest Charged",
    "Interest Earned",
    "Medical",
    "Memberships",
    "Mortgage",
    "Pharmacy",
    "Phone & Internet",
    "Refunds",
    "Reimbursements",
    "Salary",
    "Shopping",
    "Student Loan",
    "Subscriptions",
    "Taxes",
    "Travel",
    "Utilities",
    "Fitness",
    "Charity",
    "Childcare",
)

#: The ledger stops this many days before ``as_of``; the rest is statements.
HOLD_BACK_DAYS = 7

#: The account whose statement also repeats the last days already imported.
OVERLAP_ACCOUNT = "card_a"

#: Roughly this share of everyday spending is left for the agent to classify.
UNLABELLED_SHARE = 0.075


# ---- the builder -------------------------------------------------------------


@dataclass
class _Posting:
    account: str
    date: date
    amount: Decimal
    payee: str
    memo: str | None
    label: str | None
    trntype: str
    kind: str = "manual"
    source: str = "imported"
    check_num: str | None = None
    fitid: str | None = None
    order: int = 0


@dataclass
class _Series:
    kind: str
    account: str
    payee: str | None
    frequency: str
    first_due: date
    label: str | None
    memo: str | None
    to_account: str | None = None
    #: (from-date, amount): the scheduled amount from that date on.
    prices: list[tuple[date, Decimal]] = field(default_factory=list)
    actual: Callable[[date, Decimal], Decimal] | None = None
    bank_memo: str = ""
    trntype: str = "DEBIT"
    ends: date | None = None
    skips: frozenset[int] = frozenset()
    propose_last: bool = False
    #: The household forgot to enter this one's payment in the held-back month.
    forgot_recent: bool = False
    #: A spending allowance: planned, never paid, its elapsed dates dismissed.
    budget_only: bool = False
    check: bool = False

    def amount_on(self, day: date) -> Decimal:
        return [amount for start, amount in self.prices if start <= day][-1]


def _money(value: float | Decimal) -> Decimal:
    return Decimal(str(value)).quantize(CENT)


class _Running:
    """An account's posted total through a date, asked for dates in order.

    One pass instead of a sum per month. Rows posted while it is in use are not
    seen; the caller adds those itself.
    """

    def __init__(self, rows: list[_Posting]) -> None:
        self.rows = rows
        self.next = 0
        self.total = ZERO

    def through(self, day: date) -> Decimal:
        while self.next < len(self.rows) and self.rows[self.next].date <= day:
            self.total += self.rows[self.next].amount
            self.next += 1
        return self.total


class _Builder:
    def __init__(self, seed: int, as_of: date) -> None:
        self.rng = random.Random(seed)
        self.seed = seed
        self.as_of = as_of
        self.start = add_months(as_of, -HISTORY_MONTHS) + timedelta(days=1)
        self.cutoff = as_of - timedelta(days=HOLD_BACK_DAYS)
        # Each card closed a few weeks ago, so the forecast always shows two
        # statement payments: the closed statement, and the cycle since.
        self.card_days = {
            "card_a": (
                _day_of(as_of - timedelta(days=24)),
                _day_of(as_of + timedelta(days=2)),
            ),
            "card_b": (
                _day_of(as_of - timedelta(days=22)),
                _day_of(as_of + timedelta(days=4)),
            ),
        }
        self.home = self.rng.choice(_HOMES)
        self.trip_city, self.trip_state = self.rng.choice(
            [t for t in _TRIPS if t[0] != self.home.city]
        )
        self.postings: list[_Posting] = []
        self.pairs: list[tuple[_Posting, _Posting]] = []
        self.series: list[_Series] = []
        #: Per series: (seq, due, status, posting or None).
        self.schedule: list[list[tuple[int, date, str, _Posting | None]]] = []
        self.stores: dict[str, str] = {}
        self.snapshots: list[HelocSnapshotRow] = []
        #: A held-back payment's id -> the row the household entered for it.
        self.by_hand: dict[int, _Posting] = {}
        self._order = 0

    # -- helpers --

    def cents(self, low: float, high: float) -> Decimal:
        return Decimal(self.rng.randint(round(low * 100), round(high * 100))) / 100

    def days(self) -> list[date]:
        return [
            self.start + timedelta(days=n)
            for n in range((self.as_of - self.start).days + 1)
        ]

    def store(self, merchant: str) -> str:
        if merchant not in self.stores:
            self.stores[merchant] = str(self.rng.randint(102, 4890))
        return self.stores[merchant]

    def memo_for(self, merchant: _Merchant, city: str, state: str) -> str:
        code = "".join(self.rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(3))
        code += "".join(self.rng.choice("0123456789") for _ in range(3))
        return merchant.memo.format(
            store=self.store(merchant.name), city=city, st=state, code=code
        )

    def post(self, posting: _Posting) -> _Posting:
        self._order += 1
        posting.order = self._order
        self.postings.append(posting)
        return posting

    def spend(
        self,
        account: str,
        day: date,
        merchant: _Merchant,
        amount: Decimal,
        *,
        city: str | None = None,
        state: str | None = None,
        everyday: bool = True,
    ) -> None:
        label: str | None = merchant.label
        if everyday and self.rng.random() < UNLABELLED_SHARE:
            label = None
        self.post(
            _Posting(
                account,
                day,
                -amount,
                merchant.name,
                self.memo_for(
                    merchant, city or self.home.city, state or self.home.state
                ),
                label,
                "DEBIT",
            )
        )

    def transfer(
        self,
        source: str,
        target: str,
        day: date,
        amount: Decimal,
        payee: str,
        memos: tuple[str | None, str | None],
        origin: str = "imported",
    ) -> tuple[_Posting, _Posting]:
        out = self.post(
            _Posting(
                source, day, -amount, payee, memos[0], None, "XFER", "transfer", origin
            )
        )
        into = self.post(
            _Posting(
                target, day, amount, payee, memos[1], None, "XFER", "transfer", origin
            )
        )
        self.pairs.append((out, into))
        return out, into

    # -- the household --

    def build(self) -> Household:
        self.recurring_costs()
        self.fund_property_tax()
        self.payroll()
        self.everyday()
        self.december()
        self.trip()
        self.refunds_and_reimbursements()
        self.checks()
        self.heloc()
        self.savings_interest()
        self.card_payments()
        self.enter_recent_by_hand()
        return self.assemble()

    def add_series(self, series: _Series) -> None:
        """Lay out one series' dates and payments up to ``as_of``."""
        self.series.append(series)
        rows: list[tuple[int, date, str, _Posting | None]] = []
        due = series.first_due
        seq = 0
        while due <= self.as_of and (series.ends is None or due <= series.ends):
            if series.budget_only:
                if due == self.as_of:
                    break
                rows.append((seq, due, "dismissed", None))
            elif seq in series.skips:
                rows.append((seq, due, "skipped", None))
            else:
                scheduled = series.amount_on(due)
                amount = series.actual(due, scheduled) if series.actual else scheduled
                posting = self.recurring_posting(series, due, amount)
                rows.append((seq, due, "entered", posting))
            stepped = step_date(
                due, series.frequency, 1, anchor_day=series.first_due.day
            )
            assert stepped is not None  # every frequency used here repeats
            due, seq = stepped, seq + 1
        # The next scheduled date, which a cancelled series also still carries.
        rows.append((seq, due, "pending", None))
        self.schedule.append(rows)

    def recurring_posting(
        self, series: _Series, day: date, amount: Decimal
    ) -> _Posting:
        if series.to_account is not None:
            return self.transfer(
                series.account,
                series.to_account,
                day,
                amount,
                "Transfer",
                (series.bank_memo, "ONLINE TRANSFER FROM CHK XXXX0001"),
            )[0]
        signed = -amount if series.kind == "bill" else amount
        check_num = None
        memo = series.bank_memo
        if series.check:
            check_num = str(2000 + len(self.postings) % 900)
            memo = f"CHECK {check_num}"
        assert series.payee is not None
        return self.post(
            _Posting(
                series.account,
                day,
                signed,
                series.payee,
                memo,
                series.label,
                "CHECK" if series.check else series.trntype,
                check_num=check_num,
            )
        )

    def first(self, day: int, months_back: int = HISTORY_MONTHS) -> date:
        """The first date on *day* of the month on or after the history start."""
        candidate = add_months(self.start, 0, anchor_day=day)
        while candidate < self.start:
            candidate = add_months(candidate, 1, anchor_day=day)
        return add_months(candidate, HISTORY_MONTHS - months_back, anchor_day=day)

    def recurring_costs(self) -> None:
        home = self.home
        rng = self.rng
        month = add_months(self.as_of, -15)
        cancel = add_months(self.as_of, -10)

        def seasonal(peaks: dict[int, float]) -> Callable[[date, Decimal], Decimal]:
            def actual(day: date, scheduled: Decimal) -> Decimal:
                factor = peaks.get(day.month, 1.0) * rng.uniform(0.88, 1.12)
                return _money(float(scheduled) * factor)

            return actual

        electric = {
            6: 1.5,
            7: 1.85,
            8: 1.8,
            9: 1.3,
            3: 0.8,
            4: 0.75,
            5: 0.85,
            10: 0.8,
            11: 0.9,
        }
        gas = {
            12: 2.6,
            1: 3.0,
            2: 2.6,
            3: 1.7,
            11: 1.6,
            6: 0.35,
            7: 0.3,
            8: 0.3,
            9: 0.45,
        }
        mortgage = self.cents(2150, 2300)
        specs = [
            _Series(
                "bill",
                "joint",
                "Mr. Cooper",
                "monthly",
                self.first(1),
                "Mortgage",
                "Mortgage",
                prices=[(date.min, mortgage)],
                bank_memo="MR COOPER MTG PMT PPD ID: 7000041",
            ),
            _Series(
                "bill",
                "joint",
                home.electric,
                "monthly",
                self.first(18),
                "Utilities",
                "Electric",
                prices=[(date.min, self.cents(120, 150))],
                actual=seasonal(electric),
                bank_memo=f"{home.electric.upper()} BILL PAY PPD",
                propose_last=True,
            ),
            _Series(
                "bill",
                "joint",
                home.gas,
                "monthly",
                self.first(22),
                "Utilities",
                "Natural gas",
                prices=[(date.min, self.cents(55, 75))],
                actual=seasonal(gas),
                bank_memo=f"{home.gas.upper()} AUTOPAY PPD",
            ),
            _Series(
                "bill",
                "joint",
                home.water,
                "quarterly",
                self.first(12),
                "Utilities",
                "Water and sewer",
                prices=[(date.min, self.cents(160, 210))],
                actual=seasonal({7: 1.2, 8: 1.25}),
                bank_memo=f"{home.water.upper()} WEB PMT",
            ),
            _Series(
                "bill",
                "joint",
                "KinderCare",
                "monthly",
                self.first(3),
                "Childcare",
                "Tuition",
                prices=[(date.min, self.cents(1100, 1200))],
                bank_memo="KINDERCARE TUITION PPD",
            ),
            _Series(
                "bill",
                "joint",
                "GEICO",
                "monthly",
                self.first(8),
                "Insurance",
                "Auto insurance",
                prices=[(date.min, self.cents(150, 185))],
                bank_memo="GEICO AUTO PAYMENT PPD",
                forgot_recent=True,
            ),
            _Series(
                "bill",
                "joint",
                "Verizon Wireless",
                "monthly",
                self.first(14),
                "Phone & Internet",
                "Two lines",
                prices=[(date.min, self.cents(120, 150))],
                bank_memo="VERIZON WIRELESS PAYMENTS PPD",
                propose_last=True,
            ),
            _Series(
                "bill",
                "joint",
                "Xfinity",
                "monthly",
                self.first(16),
                "Phone & Internet",
                "Internet",
                prices=[(date.min, Decimal("79.99"))],
                bank_memo="COMCAST XFINITY CABLE PAYMENT PPD",
                propose_last=True,
            ),
            _Series(
                "bill",
                "joint",
                "Netflix",
                "monthly",
                self.first(9),
                "Subscriptions",
                None,
                prices=[(date.min, Decimal("15.49")), (month, Decimal("17.99"))],
                bank_memo="NETFLIX.COM LOS GATOS CA",
            ),
            _Series(
                "bill",
                "personal",
                "Spotify",
                "monthly",
                self.first(3),
                "Subscriptions",
                None,
                prices=[(date.min, Decimal("11.99"))],
                bank_memo="SPOTIFY USA NEW YORK NY",
            ),
            _Series(
                "bill",
                "personal",
                "Hulu",
                "monthly",
                self.first(21),
                "Subscriptions",
                None,
                prices=[(date.min, Decimal("7.99"))],
                ends=cancel,
                bank_memo="HULU LLC SANTA MONICA CA",
            ),
            _Series(
                "bill",
                "personal",
                "Planet Fitness",
                "monthly",
                self.first(17),
                "Fitness",
                None,
                prices=[(date.min, Decimal("24.99"))],
                skips=frozenset({7, 19}),
                bank_memo="PLANET FITNESS CLUB FEES PPD",
            ),
            _Series(
                "bill",
                "personal",
                "Toyota Financial Services",
                "monthly",
                self.first(11),
                "Auto",
                "Car loan",
                prices=[(date.min, self.cents(380, 460))],
                bank_memo="TOYOTA FINANCIAL ONLINE PMT WEB",
            ),
            _Series(
                "bill",
                "personal",
                "Vanguard",
                "monthly",
                self.first(15),
                "Investments",
                "IRA contribution",
                prices=[(date.min, Decimal("500.00"))],
                bank_memo="VANGUARD BUY INVESTMENT PPD",
            ),
            _Series(
                "bill",
                "personal",
                "Nelnet",
                "monthly",
                self.first(24),
                "Student Loan",
                "Student loan",
                prices=[(date.min, self.cents(330, 360))],
                bank_memo="NELNET STUDENT LN PPD",
            ),
            _Series(
                "bill",
                "joint",
                "State Farm",
                "yearly",
                add_months(self.as_of + timedelta(days=30), -24),
                "Insurance",
                "Homeowners insurance",
                prices=[(date.min, self.cents(1750, 1950))],
                bank_memo="STATE FARM INSURANCE PPD",
            ),
            _Series(
                "bill",
                "joint",
                "Bright Smile Dental",
                "once",
                self.as_of + timedelta(days=12),
                "Medical",
                "Crown, after insurance",
                prices=[(date.min, self.cents(950, 1250))],
            ),
            *self.allowances(),
            _Series(
                "bill",
                "joint",
                "County Treasurer",
                "semiannual",
                add_months(self.as_of + timedelta(days=40), -30),
                "Taxes",
                "Property tax",
                prices=[(date.min, self.cents(2100, 2600))],
                check=True,
            ),
            _Series(
                "bill",
                "joint",
                f"{home.state} DMV",
                "yearly",
                self.first(6, 31),
                "Auto",
                "Registration",
                prices=[(date.min, self.cents(90, 160))],
                bank_memo=f"{home.state} DMV ONLINE RENEWAL",
            ),
            _Series(
                "bill",
                "joint",
                "Costco",
                "yearly",
                self.first(27, 29),
                "Memberships",
                "Executive membership",
                prices=[(date.min, Decimal("130.00"))],
                bank_memo="COSTCO *ANNUAL RENEWAL ISSAQUAH WA",
            ),
            _Series(
                "bill",
                "joint",
                None,
                "monthly",
                self.first(5),
                None,
                "Savings sweep",
                to_account="savings",
                prices=[(date.min, Decimal("330.00"))],
                bank_memo="ONLINE TRANSFER TO SAV XXXX0003",
            ),
            _Series(
                "bill",
                "personal",
                None,
                "monthly",
                self.first(2),
                None,
                "Household contribution",
                to_account="joint",
                prices=[(date.min, Decimal("2300.00"))],
                bank_memo="ONLINE TRANSFER TO CHK XXXX0001",
            ),
        ]
        for spec in specs:
            self.add_series(spec)

    def allowances(self) -> list[_Series]:
        """Weekly spending allowances, set up ten weeks ago, for the forecast."""
        start = self.as_of - timedelta(days=70)
        return [
            _Series(
                "bill",
                "joint",
                payee,
                frequency,
                start + timedelta(days=offset),
                label,
                "Allowance",
                prices=[(date.min, amount)],
                budget_only=True,
            )
            for payee, frequency, offset, label, amount in (
                ("Groceries", "weekly", 0, "Groceries", Decimal("210.00")),
                ("Eating Out", "weekly", 3, "Dining", Decimal("95.00")),
                ("Gas", "weekly", 5, "Fuel", Decimal("60.00")),
            )
        ]

    def fund_property_tax(self) -> None:
        """Move each property-tax payment from savings a few days before it."""
        tax = next(s for s in self.series if s.payee == "County Treasurer")
        rows = self.schedule[self.series.index(tax)]
        for _, due, _, posting in rows:
            day = due - timedelta(days=3)
            if posting is None or day < self.start:
                continue
            self.transfer(
                "savings",
                "joint",
                day,
                -posting.amount,
                "Transfer",
                (
                    "ONLINE TRANSFER TO CHK XXXX0001",
                    "ONLINE TRANSFER FROM SAV XXXX0003",
                ),
            )

    def payroll(self) -> None:
        raise_on = add_months(self.as_of, -14)
        friday = self.start + timedelta(days=(4 - self.start.weekday()) % 7)
        pay_a = self.cents(2000, 2150)
        pay_b = self.cents(2000, 2100)
        self.add_series(
            _Series(
                "deposit",
                "joint",
                _EMPLOYER_A,
                "biweekly",
                friday,
                "Salary",
                "Paycheck",
                prices=[
                    (date.min, pay_a),
                    (raise_on, _money(pay_a * Decimal("1.045"))),
                ],
                bank_memo="NORTHWIND ANALYTI DIR DEP PPD",
                trntype="DIRECTDEP",
            )
        )
        self.add_series(
            _Series(
                "deposit",
                "personal",
                _EMPLOYER_B,
                "biweekly",
                friday + timedelta(days=7),
                "Salary",
                "Paycheck",
                prices=[(date.min, pay_b)],
                bank_memo="BRIGHTLINE HEALTH PAYROLL PPD",
                trntype="DIRECTDEP",
            )
        )
        bonus_day = add_months(self.as_of, -7, anchor_day=15)
        self.post(
            _Posting(
                "personal",
                bonus_day,
                self.cents(2000, 3000),
                _EMPLOYER_B,
                "BRIGHTLINE HEALTH BONUS PPD",
                "Salary",
                "DIRECTDEP",
            )
        )

    def everyday(self) -> None:
        rng = self.rng
        trip_days = self.trip_days()
        grocer = rng.choice(_GROCERS)
        for day in self.days():
            if day in trip_days:
                continue
            december = 1.2 if day.month == 12 else 1.0
            weekday = day.weekday()
            if weekday == 5:
                self.spend(
                    "card_a",
                    day,
                    grocer,
                    _money(self.cents(140, 290) * Decimal(str(december))),
                )
            if weekday in (1, 3) and rng.random() < 0.55:
                self.spend("card_a", day, rng.choice(_GROCERS), self.cents(22, 70))
            if day.day == 9 or (day.day == 23 and rng.random() < 0.6):
                self.spend("card_a", day, _COSTCO, self.cents(150, 380))
            if rng.random() < 0.3 * december:
                card = "card_a" if rng.random() < 0.4 else "card_b"
                self.spend(card, day, rng.choice(_DINING), self.cents(12, 95))
            # A Monday and Thursday coffee habit, plus the odd other weekday.
            if weekday in (0, 3) or (weekday < 5 and rng.random() < 0.3):
                self.spend("card_b", day, rng.choice(_COFFEE), self.cents(4.25, 11.5))
            if rng.random() < 0.13:
                card = "card_a" if rng.random() < 0.4 else "card_b"
                self.spend(card, day, rng.choice(_FUEL), self.cents(32, 68))
            if rng.random() < 0.045:
                self.spend("card_a", day, rng.choice(_PHARMACY), self.cents(8, 65))
            spring = 2.0 if day.month in (4, 5, 6) else 1.0
            if rng.random() < 0.04 * spring:
                self.spend("card_a", day, rng.choice(_HOME), self.cents(12, 260))
            if rng.random() < 0.14:
                self.spend("card_a", day, rng.choice(_SHOPPING), self.cents(15, 160))
            if rng.random() < 0.16:
                self.spend("card_b", day, rng.choice(_SHOPPING), self.cents(25, 190))
            if rng.random() < 0.12:
                self.spend(
                    "personal", day, rng.choice(_SHOPPING + _DINING), self.cents(9, 60)
                )

    def december(self) -> None:
        """Holiday gifts from late November until just before Christmas."""
        for day in self.days():
            if (day.month == 11 and day.day >= 25) or (
                day.month == 12 and day.day <= 22
            ):
                for _ in range(2):
                    if self.rng.random() < 0.3:
                        card = "card_a" if self.rng.random() < 0.7 else "card_b"
                        self.spend(
                            card, day, self.rng.choice(_GIFTS), self.cents(25, 180)
                        )

    def trip_days(self) -> set[date]:
        first = add_months(self.as_of, -10, anchor_day=12)
        return {first + timedelta(days=n) for n in range(5)}

    def trip(self) -> None:
        days = sorted(self.trip_days())
        city, state = self.trip_city, self.trip_state
        self.spend(
            "card_a",
            days[0] - timedelta(days=46),
            _AIRLINE,
            self.cents(480, 840),
            everyday=False,
        )
        for day in days:
            for _ in range(self.rng.randint(2, 3)):
                merchant = self.rng.choice(_TRIP_DINING)
                low, high = (5, 14) if merchant.label == "Coffee" else (18, 110)
                self.spend(
                    "card_a",
                    day,
                    merchant,
                    self.cents(low, high),
                    city=city,
                    state=state,
                )
            if self.rng.random() < 0.7:
                self.spend(
                    "card_a",
                    day,
                    _RIDESHARE,
                    self.cents(11, 38),
                    city=city,
                    state=state,
                    everyday=False,
                )
        hotel = _HOTEL
        nights = len(days) - 1
        self.spend(
            "card_a",
            days[-1],
            hotel,
            self.cents(170, 240) * nights,
            city=city,
            state=state,
            everyday=False,
        )

    def refunds_and_reimbursements(self) -> None:
        month = add_months(self.start, 1, anchor_day=13)
        while month <= self.as_of:
            merchant = self.rng.choice(_SHOPPING)
            self.post(
                _Posting(
                    "card_a",
                    month,
                    self.cents(14, 95),
                    merchant.name,
                    self.memo_for(merchant, self.home.city, self.home.state),
                    "Refunds",
                    "CREDIT",
                )
            )
            month = add_months(month, self.rng.choice((2, 3, 4)), anchor_day=13)
        month = add_months(self.start, 4, anchor_day=26)
        while month <= self.as_of:
            self.post(
                _Posting(
                    "joint",
                    month,
                    self.cents(64, 512),
                    _EMPLOYER_A,
                    "NORTHWIND ANALYTI EXP REIMB PPD",
                    "Reimbursements",
                    "CREDIT",
                )
            )
            month = add_months(month, 6, anchor_day=26)

    def checks(self) -> None:
        """Hand-entered checks: manual rows, plus the bank's copy of the last."""
        day = add_months(self.start, 2, anchor_day=4)
        number = 1101
        while day <= self.cutoff:
            payee = self.rng.choice(_CHECK_PAYEES)
            self.post(
                _Posting(
                    "joint",
                    day,
                    -self.cents(40, 220),
                    payee,
                    None,
                    "Charity",
                    "CHECK",
                    kind="withdrawal",
                    source="manual",
                    check_num=str(number),
                )
            )
            number += 1
            day = add_months(day, 4, anchor_day=4)
        # Written in the held-back month: in the ledger by hand, and on the
        # statement as the bank's record, which an import offers to match.
        written = self.cutoff + timedelta(days=3)
        amount = self.cents(40, 220)
        payee = self.rng.choice(_CHECK_PAYEES)
        self.post(
            _Posting(
                "joint",
                written,
                -amount,
                payee,
                None,
                "Charity",
                "CHECK",
                kind="withdrawal",
                source="manual",
                check_num=str(number),
            )
        )
        self.post(
            _Posting(
                "joint",
                min(written + timedelta(days=2), self.as_of),
                -amount,
                payee,
                f"CHECK {number}",
                None,
                "CHECK",
                check_num=str(number),
            )
        )

    def heloc(self) -> None:
        """A draw for a kitchen remodel, then monthly interest and payments."""
        rate = Decimal("0.0825")
        drawn = add_months(self.as_of, -20, anchor_day=6)
        amount = Decimal("18000.00")
        self.transfer(
            "heloc",
            "joint",
            drawn,
            amount,
            "HELOC Advance",
            ("HELOC ADVANCE", "ONLINE TRANSFER FROM HELOC XXXX0005"),
        )
        contractor = _CONTRACTOR
        for weeks, share in ((1, "0.40"), (5, "0.35"), (9, "0.25")):
            self.post(
                _Posting(
                    "joint",
                    drawn + timedelta(weeks=weeks),
                    -_money(amount * Decimal(share) * Decimal("0.93")),
                    contractor.name,
                    "CHECK",
                    contractor.label,
                    "CHECK",
                    check_num=str(1500 + weeks),
                )
            )
        balance = -amount
        interest_by_year: dict[int, Decimal] = defaultdict(lambda: ZERO)
        charge_day = add_months(drawn, 1, anchor_day=25)
        while charge_day <= self.as_of:
            interest = _money(-balance * rate / 12)
            self.post(
                _Posting(
                    "heloc",
                    charge_day,
                    -interest,
                    "Interest Charge",
                    "INTEREST CHARGE",
                    "Interest Charged",
                    "INT",
                )
            )
            balance -= interest
            interest_by_year[charge_day.year] += interest
            payment_day = add_months(charge_day, 1, anchor_day=10)
            payment = min(Decimal("450.00"), -balance)
            if charge_day <= self.cutoff:
                self.snapshots.append(
                    HelocSnapshotRow(
                        "heloc",
                        charge_day,
                        interest,
                        payment_day,
                        -balance,
                        charge_day + timedelta(days=14),
                        interest_by_year[charge_day.year],
                        interest_by_year[charge_day.year - 1],
                        ZERO,
                    )
                )
            if payment_day <= self.as_of and payment > 0:
                self.transfer(
                    "joint",
                    "heloc",
                    payment_day,
                    payment,
                    "HELOC Payment",
                    ("HELOC PAYMENT WEB XXXX0005", "PAYMENT RECEIVED"),
                )
                balance += payment
            charge_day = add_months(charge_day, 1, anchor_day=25)

    def running_balance(self, account: str) -> _Running:
        return _Running(
            sorted(
                (p for p in self.postings if p.account == account), key=lambda p: p.date
            )
        )

    def savings_interest(self) -> None:
        """Monthly interest on the savings balance, posted on the last day."""
        rate = Decimal("0.041")
        posted = self.running_balance("savings").through
        earned = ZERO
        month_end = add_months(self.start, 1, anchor_day=31)
        while month_end <= self.as_of:
            balance = SAVINGS_OPENING + posted(month_end) + earned
            interest = _money(balance * rate / 12)
            self.post(
                _Posting(
                    "savings",
                    month_end,
                    interest,
                    "Interest Payment",
                    "INTEREST PAYMENT",
                    "Interest Earned",
                    "INT",
                )
            )
            earned += interest
            month_end = add_months(month_end, 1, anchor_day=31)

    def card_payments(self) -> None:
        """Pay each card's statement balance in full on its due date.

        Each payment lands before the card's next close, which is why adding it
        to ``paid`` is enough to keep the next statement right.
        """
        for card, source, close, due in (
            ("card_a", "joint", *self.card_days["card_a"]),
            ("card_b", "personal", *self.card_days["card_b"]),
        ):
            charged = self.running_balance(card).through
            paid = ZERO
            closing = add_months(self.start, 0, anchor_day=close)
            if closing < self.start:
                closing = add_months(closing, 1, anchor_day=close)
            while closing <= self.as_of:
                owed = -(charged(closing) + paid)
                pay_on = _due_after(closing, due)
                if owed > 0 and pay_on <= self.as_of:
                    self.transfer(
                        source,
                        card,
                        pay_on,
                        owed,
                        "Card Payment",
                        (
                            f"{_CARD_BANK[card]} CARD PAYMENT WEB",
                            "AUTOMATIC PAYMENT - THANK YOU",
                        ),
                    )
                    paid += owed
                closing = add_months(closing, 1, anchor_day=close)

    # -- assembly --

    def assemble(self) -> Household:
        postings = sorted(self.postings, key=lambda p: (p.date, p.order))
        counters: dict[tuple[str, date], int] = defaultdict(int)
        for posting in postings:
            if posting.source == "imported":
                counters[(posting.account, posting.date)] += 1
                posting.fitid = (
                    f"DEMO{_ACCOUNT_CODES[posting.account]}{posting.date:%Y%m%d}"
                    f"{counters[(posting.account, posting.date)]:03d}"
                )

        # The ledger holds everything up to the cutoff, plus hand-entered rows
        # up to as_of; a transfer leg is held back only with its partner.
        in_ledger = [
            p for p in postings if p.date <= self.cutoff or p.source == "manual"
        ]
        index = {id(p): n for n, p in enumerate(in_ledger)}

        periods = self.import_periods()
        imports: list[ImportRow] = []
        import_of: dict[int, int] = {}
        for account, ends in periods.items():
            previous = self.start - timedelta(days=1)
            for end in ends:
                members = [
                    p
                    for p in in_ledger
                    if p.account == account
                    and p.source == "imported"
                    and previous < p.date <= end
                ]
                if members:
                    key = len(imports) + 1
                    imported_at = datetime.combine(
                        end + timedelta(days=1), time(9, len(imports) % 60)
                    )
                    imports.append(
                        ImportRow(
                            key,
                            account,
                            imported_at,
                            members[0].date,
                            members[-1].date,
                            len(members),
                        )
                    )
                    for member in members:
                        import_of[id(member)] = key
                previous = end
        recorded = {row.key: row.imported_at for row in imports}

        entries = tuple(
            EntryRow(
                index=n,
                account=p.account,
                date=p.date,
                amount=p.amount,
                payee=p.payee,
                memo=p.memo,
                kind=p.kind,
                source=p.source,
                fitid=p.fitid,
                label=p.label,
                trntype=p.trntype,
                check_num=p.check_num,
                import_key=import_of.get(id(p)),
                recorded_at=recorded[import_of[id(p)]]
                if id(p) in import_of
                else datetime.combine(p.date, time(19, 30)),
            )
            for n, p in enumerate(in_ledger)
        )
        transfers = tuple(
            TransferRow(index[id(out)], index[id(into)])
            for out, into in self.pairs
            if id(out) in index and id(into) in index
        )
        recurring, occurrences = self.recurring_rows(index)
        accounts = self.account_rows(entries, postings, recurring)
        statements = self.statements(postings, accounts)
        payees = sorted(
            {s.payee for s in self.series if s.payee is not None}
            | {e.payee for e in entries if e.source == "manual"}
        )
        return Household(
            seed=self.seed,
            as_of=self.as_of,
            start=self.start,
            cutoff=self.cutoff,
            home_city=f"{self.home.city} {self.home.state}",
            accounts=accounts,
            labels=LABELS,
            payees=tuple(payees),
            entries=entries,
            transfers=transfers,
            recurring=recurring,
            occurrences=occurrences,
            imports=tuple(imports),
            heloc_snapshots=tuple(self.snapshots),
            statements=statements,
        )

    def import_periods(self) -> dict[str, list[date]]:
        """When each account's statements were downloaded: monthly, by cycle."""
        periods: dict[str, list[date]] = {}
        closes = {**_CLOSE_DAYS, **{k: v[0] for k, v in self.card_days.items()}}
        for account, close in closes.items():
            ends: list[date] = []
            end = add_months(self.start, 0, anchor_day=close)
            while end < self.cutoff:
                if end >= self.start:
                    ends.append(end)
                end = add_months(end, 1, anchor_day=close)
            ends.append(self.cutoff)
            periods[account] = ends
        return periods

    def enter_recent_by_hand(self) -> None:
        """Enter most held-back recurring payments by hand, as a household does.

        Without this every series would be past due on ``as_of``, because its
        latest payment is only on a statement. A few stay past due: the series
        with a proposed link, and the one the household forgot. Importing the
        statements then offers each hand-entered row a match.
        """
        for series, rows in zip(self.series, self.schedule, strict=True):
            if series.propose_last or series.forgot_recent:
                continue
            for _, _, status, posting in rows:
                if status != "entered" or posting is None:
                    continue
                if not self.cutoff < posting.date <= self.as_of:
                    continue
                self.by_hand[id(posting)] = self.hand_entry(series, posting)

    def hand_entry(self, series: _Series, paid: _Posting) -> _Posting:
        """What "Enter in ledger" writes for one payment (``enter_recurring``)."""
        if series.to_account is not None:
            return self.transfer(
                series.account,
                series.to_account,
                paid.date,
                -paid.amount,
                "Transfer",
                (series.memo, series.memo),
                origin="manual",
            )[0]
        assert series.payee is not None
        return self.post(
            _Posting(
                series.account,
                paid.date,
                paid.amount,
                series.payee,
                series.memo,
                series.label,
                paid.trntype,
                kind="withdrawal" if paid.amount < 0 else "deposit",
                source="manual",
            )
        )

    def recorded(self, posting: _Posting, index: dict[int, int]) -> _Posting | None:
        """The ledger row that records a payment: the bank's, or the hand-entered."""
        if id(posting) in index and posting.date <= self.cutoff:
            return posting
        return self.by_hand.get(id(posting))

    def settled(
        self, row: tuple[int, date, str, _Posting | None], index: dict[int, int]
    ) -> bool:
        """Whether an occurrence is resolved in the ledger on ``as_of``."""
        _, due, status, posting = row
        if status == "skipped":
            return due <= self.cutoff
        if status == "dismissed":
            return True
        return posting is not None and self.recorded(posting, index) is not None

    def occurrence(
        self,
        key: int,
        series: _Series,
        row: tuple[int, date, str, _Posting | None],
        index: dict[int, int],
    ) -> OccurrenceRow:
        """A settled occurrence: skipped, or entered and linked to its entry."""
        seq, due, status, posting = row
        amount = series.amount_on(due)
        if posting is None:
            return OccurrenceRow(key, seq, due, status, amount, None, None, None)
        entry = self.recorded(posting, index)
        assert entry is not None
        source = "manual" if entry.source == "manual" else "auto"
        return OccurrenceRow(
            key, seq, due, status, amount, index[id(entry)], source, "accepted"
        )

    def recurring_rows(
        self, index: dict[int, int]
    ) -> tuple[tuple[RecurringRow, ...], tuple[OccurrenceRow, ...]]:
        items: list[RecurringRow] = []
        occurrences: list[OccurrenceRow] = []
        for key, (series, rows) in enumerate(
            zip(self.series, self.schedule, strict=True), 1
        ):
            settled = list(takewhile(lambda row: self.settled(row, index), rows))
            resolved = [self.occurrence(key, series, row, index) for row in settled]
            seq, due = rows[len(settled)][:2]
            if series.propose_last and resolved and resolved[-1].status == "entered":
                # The latest payment is imported but not yet reviewed.
                last = resolved.pop()
                resolved.append(
                    replace(
                        last,
                        status="pending",
                        scheduled_amount=None,
                        link_status="proposed",
                    )
                )
                next_date = last.due_date
            else:
                resolved.append(
                    OccurrenceRow(key, seq, due, "pending", None, None, None, None)
                )
                next_date = due
            occurrences.extend(resolved)
            items.append(
                RecurringRow(
                    key=key,
                    kind=series.kind,
                    account=series.account,
                    to_account=series.to_account,
                    payee=series.payee,
                    amount=series.prices[-1][1],
                    frequency=series.frequency,
                    next_date=next_date,
                    anchor_day=series.first_due.day,
                    memo=series.memo,
                    active=series.ends is None,
                    label=series.label,
                    budget_only=series.budget_only,
                )
            )
        return tuple(items), tuple(occurrences)

    def account_rows(
        self,
        entries: tuple[EntryRow, ...],
        postings: list[_Posting],
        recurring: tuple[RecurringRow, ...],
    ) -> tuple[AccountRow, ...]:
        lows = projected_lows(recurring, self.as_of)
        rows = []
        for spec in _ACCOUNTS:
            net = [e for e in entries if e.account == spec.key]
            opening = spec.opening_balance
            if spec.kind == "checking":
                # Enough that the account never dips below a cushion.
                running, lowest = ZERO, ZERO
                for posting in postings:
                    if posting.account != spec.key:
                        continue
                    running += posting.amount
                    lowest = min(lowest, running)
                opening = max(opening, _money(_CUSHIONS[spec.key] - lowest))
                # Low enough that the forecast dips toward zero, never below.
                today = sum((e.amount for e in net), ZERO)
                floor = self.cents(*_FORECAST_FLOORS[spec.key])
                opening = max(opening, floor - lows[spec.key] - today)
            row = replace(spec, opening_balance=opening)
            if spec.kind == "credit":
                # What the bank reported at the last import: owed as of then.
                close, due = self.card_days[spec.key]
                row = replace(
                    row,
                    statement_close_day=close,
                    payment_due_day=due,
                    statement_balance=opening
                    + sum((e.amount for e in net if e.date <= self.cutoff), ZERO),
                    statement_balance_asof=self.cutoff,
                )
            rows.append(row)
        return tuple(rows)

    def statements(
        self, postings: list[_Posting], accounts: tuple[AccountRow, ...]
    ) -> tuple[Statement, ...]:
        out = []
        for account in accounts:
            overlap_from = (
                self.cutoff - timedelta(days=9)
                if account.key == OVERLAP_ACCOUNT
                else None
            )
            start = overlap_from or self.cutoff + timedelta(days=1)
            members = [
                p
                for p in postings
                if p.account == account.key
                and p.source == "imported"
                and p.date >= start
            ]
            overlap = sum(1 for p in members if p.date <= self.cutoff)
            if len(members) == overlap:
                continue  # nothing new that week, so no statement to import
            balance = (
                account.opening_balance
                + sum(
                    (
                        p.amount
                        for p in postings
                        if p.account == account.key and p.source == "imported"
                    ),
                    ZERO,
                )
                + sum(
                    (
                        p.amount
                        for p in postings
                        if p.account == account.key
                        and p.source == "manual"
                        and p.date <= self.cutoff
                    ),
                    ZERO,
                )
            )
            out.append(
                Statement(
                    account=account.key,
                    filename=f"{account.key.replace('_', '-')}.qfx",
                    start=start,
                    end=self.as_of,
                    transactions=tuple(
                        StatementTxn(
                            p.date,
                            p.amount,
                            p.fitid or "",
                            p.payee,
                            p.memo,
                            p.trntype,
                            p.check_num,
                        )
                        for p in members
                    ),
                    ledger_balance=balance,
                    overlap_count=overlap,
                )
            )
        return tuple(out)


_ACCOUNT_CODES = {
    "joint": "01",
    "personal": "02",
    "savings": "03",
    "card_a": "04",
    "card_b": "05",
    "heloc": "06",
}
#: The least each checking account ever holds; personal runs leaner.
_CUSHIONS = {"joint": Decimal("400"), "personal": Decimal("1300")}
#: How far ahead the forecast stays above zero, and its lowest point's range.
FORECAST_DAYS = 182
_FORECAST_FLOORS = {"joint": (250, 650), "personal": (200, 500)}
_CARD_BANK = {"card_a": "NORTHBRIDGE", "card_b": "SUMMIT FCU"}
_CLOSE_DAYS = {"joint": 31, "personal": 31, "savings": 31, "heloc": 25}

_ACCOUNTS = (
    AccountRow(
        "joint",
        "Joint Checking",
        "checking",
        "Northbridge Bank",
        "CHECKING",
        "DEMO-0001",
        DEMO_ROUTING,
        Decimal("4000.00"),
    ),
    AccountRow(
        "personal",
        "Personal Checking",
        "checking",
        "Summit Federal Credit Union",
        "CHECKING",
        "DEMO-0002",
        DEMO_ROUTING,
        Decimal("6000.00"),
    ),
    AccountRow(
        "savings",
        "High-Yield Savings",
        "savings",
        "Northbridge Bank",
        "SAVINGS",
        "DEMO-0003",
        DEMO_ROUTING,
        SAVINGS_OPENING,
    ),
    AccountRow(
        "card_a",
        "Household Visa",
        "credit",
        "Northbridge Bank",
        "CREDITCARD",
        "DEMO-0004",
        None,
    ),
    AccountRow(
        "card_b",
        "Rewards Mastercard",
        "credit",
        "Summit Federal Credit Union",
        "CREDITCARD",
        "DEMO-0005",
        None,
    ),
    AccountRow(
        "heloc",
        "Home Equity Line",
        "heloc",
        "Northbridge Bank",
        "CREDITLINE",
        "DEMO-0006",
        DEMO_ROUTING,
        credit_limit=Decimal("60000.00"),
        interest_rate=Decimal("0.082500"),
    ),
)


def _due_after(closing: date, due_day: int) -> date:
    """The first ``due_day`` strictly after a statement closes."""
    candidate = add_months(closing, 0, anchor_day=due_day)
    if candidate <= closing:
        candidate = add_months(closing, 1, anchor_day=due_day)
    return candidate


def _day_of(day: date) -> int:
    """A day of the month every month has, so a cycle never drifts."""
    return min(day.day, 28)


def projected_lows(
    recurring: tuple[RecurringRow, ...], as_of: date
) -> dict[str, Decimal]:
    """Each bank account's lowest forecast point over ``FORECAST_DAYS``, from zero.

    Runs the app's own projection over the schedule, which is what the Cash Flow
    Forecast draws for a bank account, so an opening balance can be set to keep
    it just above zero.
    """
    ids = {key: n for n, key in enumerate(_ACCOUNT_CODES, 1)}
    series = [
        projection.Series(
            item_id=row.key,
            kind=row.kind,
            amount=row.amount,
            frequency=row.frequency,
            payee=row.payee or "Transfer",
            account_id=ids[row.account],
            account_name=row.account,
            to_account_id=ids[row.to_account] if row.to_account else None,
            to_account_name=row.to_account,
            seed_date=row.next_date,
            anchor_day=row.anchor_day,
        )
        for row in recurring
        if row.active
    ]
    banks = [a.key for a in _ACCOUNTS if a.kind in ("checking", "savings")]
    result = projection.build_forecast(
        series,
        [],
        [projection.Account(ids[key], key, ZERO) for key in banks],
        as_of,
        as_of + timedelta(days=FORECAST_DAYS),
        today=as_of,
    )
    return {
        line.account_name: min(point.balance for point in line.daily)
        for line in result.accounts
    }


def generate(seed: int, as_of: date) -> Household:
    """The household for *seed*, with its history ending on *as_of*."""
    return _Builder(seed, as_of).build()


# ---- QFX ----------------------------------------------------------------------


def _ofx_date(day: date) -> str:
    return f"{day:%Y%m%d}120000[0:GMT]"


def render_qfx(statement: Statement, account: AccountRow) -> str:
    """One OFX-SGML (QFX) statement file, the layout banks download."""
    txns = "".join(
        "<STMTTRN>"
        f"<TRNTYPE>{t.trntype}"
        f"<DTPOSTED>{_ofx_date(t.date)}"
        f"<TRNAMT>{t.amount}"
        f"<FITID>{t.fitid}"
        + (f"<CHECKNUM>{t.check_num}" if t.check_num else "")
        + f"<NAME>{_sgml(t.name)}"
        + (f"<MEMO>{_sgml(t.memo)}" if t.memo else "")
        + "</STMTTRN>\n"
        for t in statement.transactions
    )
    span = (
        f"<BANKTRANLIST><DTSTART>{_ofx_date(statement.start)}"
        f"<DTEND>{_ofx_date(statement.end)}\n{txns}</BANKTRANLIST>"
    )
    balance = (
        f"<LEDGERBAL><BALAMT>{statement.ledger_balance}"
        f"<DTASOF>{_ofx_date(statement.end)}</LEDGERBAL>"
    )
    if account.kind == "credit":
        body = (
            "<CREDITCARDMSGSRSV1><CCSTMTTRNRS><TRNUID>0"
            "<STATUS><CODE>0<SEVERITY>INFO</STATUS><CCSTMTRS><CURDEF>USD"
            f"<CCACCTFROM><ACCTID>{account.account_number}</CCACCTFROM>\n"
            f"{span}\n{balance}</CCSTMTRS></CCSTMTTRNRS></CREDITCARDMSGSRSV1>"
        )
    else:
        body = (
            "<BANKMSGSRSV1><STMTTRNRS><TRNUID>0"
            "<STATUS><CODE>0<SEVERITY>INFO</STATUS><STMTRS><CURDEF>USD"
            f"<BANKACCTFROM><BANKID>{account.routing_number}"
            f"<ACCTID>{account.account_number}<ACCTTYPE>{account.acct_type}</BANKACCTFROM>\n"
            f"{span}\n{balance}</STMTRS></STMTTRNRS></BANKMSGSRSV1>"
        )
    return (
        "OFXHEADER:100\nDATA:OFXSGML\nVERSION:102\nSECURITY:NONE\nENCODING:USASCII\n"
        "CHARSET:1252\nCOMPRESSION:NONE\nOLDFILEUID:NONE\nNEWFILEUID:NONE\n\n"
        "<OFX><SIGNONMSGSRSV1><SONRS><STATUS><CODE>0<SEVERITY>INFO</STATUS>"
        f"<DTSERVER>{_ofx_date(statement.end)}<LANGUAGE>ENG"
        f"<FI><ORG>{_sgml(account.institution)}<FID>{DEMO_FID}</FI></SONRS>"
        f"</SIGNONMSGSRSV1>\n{body}</OFX>\n"
    )


def _sgml(text: str) -> str:
    """Banks send ``&`` raw in SGML text, and the parser reads it that way."""
    return text.replace("<", "").replace(">", "")
