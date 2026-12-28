"""Pydantic request/response schemas for the midinero API.

Money fields are serialized as ``str`` (JSON-safe ``Decimal``) to avoid
float rounding in transit — the frontend parses them for display only.
"""

from __future__ import annotations

import uuid
from datetime import date as Date
from datetime import datetime
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.heloc import normalize_lender_date
from app.models import AccountKind, ChatRole, EntryKind, IdentifierKind, RecurringKind
from app.money import MoneyValueError, to_decimal

# ---- accounts ---------------------------------------------------------------


def _non_negative_decimal(field: str, value: str | None) -> str | None:
    """Validate an optional money/rate string as an exact non-negative decimal.

    Parsing goes through ``app.money.to_decimal`` so the value never touches a
    binary float, and a genuine ``"0"`` is preserved as zero rather than being
    conflated with "not supplied" (``None``).
    """
    if value is None:
        return None
    text = value.strip()
    if not text:
        raise ValueError(f"{field} must be a decimal number")
    try:
        parsed = to_decimal(text)
    except MoneyValueError as exc:
        raise ValueError(f"{field} must be a decimal number") from exc
    if not parsed.is_finite():
        raise ValueError(f"{field} must be a finite decimal number")
    if parsed < 0:
        raise ValueError(f"{field} must not be negative")
    return str(parsed)


class AccountCreate(BaseModel):
    name: str = Field(min_length=1)
    kind: AccountKind
    institution_name: str | None = None
    opening_balance: str | None = None
    # Credit-card statement-cycle day-of-month (1–31); only meaningful for
    # CREDIT accounts. Days 1–28 are exact; 29–31 mean "last day of the month"
    # (clamped per-month in the forecast). Declaratively bounded so any non-null
    # value is in range.
    statement_close_day: int | None = Field(default=None, ge=1, le=31)
    payment_due_day: int | None = Field(default=None, ge=1, le=31)
    # HELOC facility terms (feature #0175): the total line and the current
    # annual percentage rate. Exact decimal strings, non-negative; only
    # meaningful for a HELOC account.
    credit_limit: str | None = None
    interest_rate: str | None = None

    @field_validator("credit_limit", "interest_rate")
    @classmethod
    def _terms_non_negative(cls, value: str | None, info: ValidationInfo) -> str | None:
        return _non_negative_decimal(info.field_name or "value", value)


class AccountOut(BaseModel):
    id: int
    name: str
    kind: AccountKind
    institution_name: str | None
    opening_balance: str = "0"
    current_balance: str | None = None
    statement_close_day: int | None = None
    payment_due_day: int | None = None
    # The bank-reported statement balance (QFX LEDGERBAL) and its as-of date —
    # the forecast anchor for a card's two-payoff line (``None`` until a credit
    # QFX is imported; distinct from the ledger-derived ``current_balance``).
    statement_balance: str | None = None
    statement_balance_asof: Date | None = None
    # HELOC facility terms (feature #0175). ``None`` on every other account
    # kind, and on a HELOC whose terms have not been recorded yet — midinero
    # never guesses a facility's line or rate.
    credit_limit: str | None = None
    interest_rate: str | None = None


class AccountUpdate(BaseModel):
    """Partial account update; an empty body is a no-op 200."""

    name: str | None = None
    institution_name: str | None = None
    opening_balance: str | None = None
    statement_close_day: int | None = Field(default=None, ge=1, le=31)
    payment_due_day: int | None = Field(default=None, ge=1, le=31)
    credit_limit: str | None = None
    interest_rate: str | None = None

    @field_validator("credit_limit", "interest_rate")
    @classmethod
    def _terms_non_negative(cls, value: str | None, info: ValidationInfo) -> str | None:
        return _non_negative_decimal(info.field_name or "value", value)


# ---- HELOC (feature #0175) --------------------------------------------------


class HelocSnapshotIn(BaseModel):
    """A user-reviewed set of lender-reported HELOC figures, as of a date.

    Every monetary field is independently optional so a partial report is
    recordable, and each is an exact non-negative decimal string. A supplied
    ``"0"`` is a genuine zero (no late fees this period), distinct from ``None``
    (the lender did not report it).

    Sentinel dates are normalized to absent at this boundary: the observed
    ``1900-01-01`` payoff sentinel becomes ``None`` rather than an overdue
    obligation (see ``app.heloc.normalize_lender_date``).
    """

    as_of: Date
    amount_due: str | None = None
    next_due_date: Date | None = None
    payoff_amount: str | None = None
    payoff_through_date: Date | None = None
    interest_ytd: str | None = None
    interest_prior_year: str | None = None
    late_fees: str | None = None

    @field_validator(
        "amount_due",
        "payoff_amount",
        "interest_ytd",
        "interest_prior_year",
        "late_fees",
    )
    @classmethod
    def _money_non_negative(cls, value: str | None, info: ValidationInfo) -> str | None:
        return _non_negative_decimal(info.field_name or "value", value)

    @field_validator("next_due_date", "payoff_through_date")
    @classmethod
    def _drop_sentinel_dates(cls, value: Date | None) -> Date | None:
        return normalize_lender_date(value)


class HelocSnapshotOut(BaseModel):
    """A stored lender snapshot. Every value here is *lender-reported*, dated
    ``as_of`` — never a midinero calculation."""

    id: int
    account_id: int
    as_of: Date
    amount_due: str | None = None
    next_due_date: Date | None = None
    payoff_amount: str | None = None
    payoff_through_date: Date | None = None
    interest_ytd: str | None = None
    interest_prior_year: str | None = None
    late_fees: str | None = None
    # Provenance, stated in the payload rather than assumed by the reader.
    source: Literal["lender_reported"] = "lender_reported"


class HelocTermsIn(BaseModel):
    """The HELOC's current terms, updated alongside a snapshot submission.

    Terms are *account* state, not dated facts, so they update in place through
    the account boundary while the snapshot appends a new dated row.
    """

    credit_limit: str | None = None
    interest_rate: str | None = None

    @field_validator("credit_limit", "interest_rate")
    @classmethod
    def _terms_non_negative(cls, value: str | None, info: ValidationInfo) -> str | None:
        return _non_negative_decimal(info.field_name or "value", value)


class HelocSnapshotSubmit(HelocSnapshotIn, HelocTermsIn):
    """One atomic HELOC edit: current terms plus a new dated lender snapshot.

    A validation failure rejects the whole submission, so terms are never
    updated without the snapshot that accompanied them (or vice versa).
    """


class HelocDerivedOut(BaseModel):
    """Values midinero *calculates* from the signed ledger balance and terms.

    Kept in their own object so a reader can never mistake a derivation for a
    lender fact. ``balance`` is the shared signed balance — negative when the
    facility owes money, exactly as a credit card — and ``amount_owed`` is its
    positive magnitude, which the UI must label "Amount owed".
    """

    balance: str
    amount_owed: str
    account_credit: str
    available_credit: str | None = None
    utilization_percent: str | None = None


class HelocDetailOut(BaseModel):
    """The composed HELOC account view (story #0179).

    Three sources, deliberately not blended: ``account``/``derived`` are ledger
    facts and calculations, ``snapshot`` is the latest lender report, and
    ``snapshot_stale`` applies the documented age rule to it. A missing snapshot
    is ``None`` — never a zero-filled placeholder.
    """

    account: AccountOut
    derived: HelocDerivedOut
    snapshot: HelocSnapshotOut | None = None
    snapshot_stale: bool = False
    stale_after_days: int


class IdentifierCreate(BaseModel):
    kind: IdentifierKind
    routing_number: str | None = None
    account_number: str
    institution_id: str | None = None


class IdentifierOut(BaseModel):
    id: int
    account_id: int
    kind: IdentifierKind
    routing_number: str | None
    account_number: str
    institution_id: str | None


# ---- import -----------------------------------------------------------------


class ImportTxn(BaseModel):
    trntype: str
    date: Date
    amount: str
    fitid: str | None
    name: str
    memo: str | None = None
    check_num: str | None = None


class ImportIdentifier(BaseModel):
    kind: IdentifierKind
    routing_number: str | None = None
    account_number: str | None = None
    institution_id: str | None = None


class ImportParseResponse(BaseModel):
    kind: IdentifierKind
    # The *source* family the statement describes: ``bank`` (checking/savings),
    # ``credit`` (a card), or ``heloc`` (a ``CREDITLINE`` bank container — story
    # #0177). ``kind`` above stays the identifier's natural-key family, which a
    # credit line shares with ordinary bank accounts.
    source_kind: Literal["bank", "credit", "heloc"] = "bank"
    # The account kind a first import of this statement creates. The file — not
    # the user — determines it.
    account_kind: AccountKind = AccountKind.CHECKING
    identifiers: ImportIdentifier
    institution_id: str | None = None
    transactions: list[ImportTxn]
    transaction_count: int
    total_amount: str = "0"
    bound_account_id: int | None = None
    # Set when this file, or its account and dates, was imported before (#0417).
    repeat_warning: str | None = None


class CommitImportRequest(BaseModel):
    account_id: int


class ImportSummary(BaseModel):
    account_id: int
    account_name: str | None = None
    inserted_count: int
    skipped_count: int


# ---- ledger -----------------------------------------------------------------


class LedgerCreateRequest(BaseModel):
    label_id: int | None = None
    date: Date
    amount: str
    kind: EntryKind = EntryKind.MANUAL
    # ``payee`` is optional because a transfer derives it (e.g. "Transfer"); the
    # Withdrawal/Deposit editor still requires it (the form enforces that).
    payee: str | None = None
    memo: str | None = None
    check_num: str | None = None
    # Required when ``kind == transfer``: the account the money moves TO. The
    # account this request is sent to (the URL account) is always the From side.
    to_account_id: int | None = None


class LedgerUpdateRequest(BaseModel):
    label_id: int | None = None
    date: Date | None = None
    amount: str | None = None
    kind: EntryKind | None = None
    payee: str | None = None
    memo: str | None = None
    check_num: str | None = None
    # Echoed back for an edited transfer leg; the backend rebalances the linked
    # pair against whatever To account the transfer already has.
    to_account_id: int | None = None


class ReconcileMatchRequest(BaseModel):
    """Manual match target: the series (bill/deposit) whose **current pending
    occurrence** the ledger entry should be linked to.

    The server resolves the occurrence from ``item_id``, so the client never
    needs to track occurrence ids — it just picks the series from the grid.
    """

    item_id: int


class ReconciliationOut(BaseModel):
    """The active reconciliation link for a ledger entry (Phase 6).

    ``proposed`` links drive the expanded super row with Accept/Change;
    ``accepted`` links render collapsed with a "matched" indicator. Money values
    are Decimal strings — the bank's values always win on match (the ledger
    entry keeps its own payee/date/amount).
    """

    link_id: int
    status: str  # LinkStatus: proposed | accepted
    source: str  # LinkSource: auto | manual
    occurrence_id: int
    due_date: Date
    scheduled_amount: str
    item_id: int
    series_payee: str
    kind: str  # RecurringKind: bill | deposit


class EntryLinkOut(BaseModel):
    """An imported entry's match to an unreconciled **manual** ledger entry
    (issue #0035).

    ``proposed`` drives the ledger's Accept/Unmatch affordance (the manual entry
    still exists, so ``manual_*`` fields describe it); ``accepted`` marks the
    imported entry matched — the manual entry has been deleted and the manual
    fields are ``None``.
    """

    link_id: int
    status: str  # LinkStatus: proposed | accepted
    source: str  # LinkSource: auto
    manual_entry_id: int | None
    manual_payee: str | None
    manual_date: Date | None
    manual_amount: str | None  # signed, decimal string for the manual row


class TransferOut(BaseModel):
    """The double entry a ``kind == transfer`` row belongs to (issue #0037).

    ``from_account_id``/``to_account_id`` are the accounts on either side of the
    move; the row this is attached to is one of the two legs (negative on the
    From side, positive on the To side).
    """

    id: int
    from_entry_id: int
    to_entry_id: int
    from_account_id: int
    to_account_id: int


class LedgerEntryOut(BaseModel):
    label_id: int | None = None
    id: int
    date: Date
    amount: str
    kind: str = EntryKind.MANUAL.value
    payee: str
    memo: str | None = None
    check_num: str | None = None
    source: str
    status: str
    match_state: str
    running_balance: str
    label: LabelOut | None = None
    original_amount: str | None = None
    original_date: Date | None = None
    original_payee: str | None = None
    original_memo: str | None = None
    original_check_num: str | None = None
    original_fitid: str | None = None
    reconciliation: ReconciliationOut | None = None
    manual_match: EntryLinkOut | None = None
    transfer: TransferOut | None = None


class LedgerPageOut(BaseModel):
    """A bounded window of ledger rows, ordered ascending (oldest first).

    ``balance_before`` is the running sum (including the account opening
    balance) strictly before the window's first row — correct for any window, so
    the client can drop out-of-window rows without corrupting balances. Pass
    ``prev_cursor`` as ``before`` to fetch the next older window, ``next_cursor``
    as ``after`` to fetch the next newer window; either is ``None`` when no rows
    exist in that direction, and a window with neither cursor is the most recent
    page.
    """

    account_id: int
    balance_before: str
    entries: list[LedgerEntryOut]
    prev_cursor: str | None = None
    next_cursor: str | None = None


class LedgerSearchEntryOut(BaseModel):
    """One matching ledger row in search results.

    Deliberately omits ``running_balance``: matches are filtered out of the
    full ledger, so they are not contiguous in ``(date, id)`` order and a
    per-row running balance would imply the wrong bookkeeping. Instead search
    reports ``total_matches``/``total_sum`` at the page level, and each row
    carries its owning ``account_id``/``account_name`` so a cross-account
    search can annotate which account the match belongs to.
    """

    label_id: int | None = None

    id: int
    account_id: int
    account_name: str | None = None
    date: Date
    amount: str
    kind: str = EntryKind.MANUAL.value
    payee: str
    memo: str | None = None
    check_num: str | None = None
    source: str
    status: str
    match_state: str
    label: LabelOut | None = None
    original_amount: str | None = None
    original_date: Date | None = None
    original_payee: str | None = None
    original_memo: str | None = None
    original_check_num: str | None = None
    original_fitid: str | None = None


class LedgerSearchOut(BaseModel):
    """One bounded page of ledger search matches, ascending (oldest first).

    ``total_matches`` and ``total_sum`` (sum of the matched signed amounts) are
    computed over the *entire* filtered result set, independent of pagination,
    so the client can show "N matches · $sum" while only rendering one page.
    ``prev_cursor``/``next_cursor`` behave like ``LedgerPageOut`` (all match
    cursors use the same ``(date, id)`` keyset encoding).
    """

    entries: list[LedgerSearchEntryOut]
    total_matches: int
    total_sum: str
    prev_cursor: str | None = None
    next_cursor: str | None = None


# ---- cursor helpers ---------------------------------------------------------


def encode_cursor(entry_date: Date, entry_id: int) -> str:
    """Encode a keyset ``(date, id)`` cursor as ``<iso-date>:<id>``."""
    return f"{entry_date.isoformat()}:{entry_id}"


def decode_cursor(value: str | None) -> tuple[Date, int] | None:
    """Decode a keyset cursor, or ``None`` when absent/invalid."""
    if not value:
        return None
    try:
        date_part, id_part = value.rsplit(":", 1)
        return Date.fromisoformat(date_part), int(id_part)
    except ValueError, AttributeError:
        return None


# ---- payees / labels --------------------------------------------------------


# A CSS hex color ``#rrggbb``. Enforced server-side (not just client-side) so a
# stray API value can never store an invalid color that silently degrades pill
# rendering. ``field_validator(mode="before")`` strips/lowercases before the
# pattern check so ``" #FF0000 "`` normalizes to ``"#ff0000"``.
_HEX_COLOR = r"^#[0-9a-fA-F]{6}$"


def _normalize_hex(value: object) -> object:
    if value is None or not isinstance(value, str):
        return value
    return value.strip().lower()


class PayeeCreate(BaseModel):
    name: str = Field(min_length=1)


class PayeeOut(BaseModel):
    id: int
    name: str


class LabelCreate(BaseModel):
    name: str = Field(min_length=1)
    color: str | None = Field(default=None, pattern=_HEX_COLOR)

    @field_validator("color", mode="before")
    @classmethod
    def _color(cls, v: object) -> object:
        return _normalize_hex(v)


class LabelUpdate(BaseModel):
    color: str = Field(pattern=_HEX_COLOR)

    @field_validator("color", mode="before")
    @classmethod
    def _color(cls, v: object) -> object:
        return _normalize_hex(v)


class LabelOut(BaseModel):
    id: int
    name: str
    color: str
    spending_visible: bool


class LabelWithUsage(LabelOut):
    # Number of distinct entities (ledger entries + recurring series) using the
    # tag; a tag is undeletable while ``usage > 0``.
    usage: int = 0


class LabelSpendingVisibilityUpdate(BaseModel):
    id: int
    spending_visible: bool


class LabelSpendingVisibilityRequest(BaseModel):
    labels: list[LabelSpendingVisibilityUpdate]

    @field_validator("labels")
    @classmethod
    def _unique_ids(
        cls, value: list[LabelSpendingVisibilityUpdate]
    ) -> list[LabelSpendingVisibilityUpdate]:
        if len({item.id for item in value}) != len(value):
            raise ValueError("label ids must be unique")
        return value


class LedgerSearchSelection(BaseModel):
    label_scope: int | Literal["unlabelled"] | None = None
    budget_direction: Literal["outflow", "inflow"] | None = None
    entry_ids: list[int] | None = None
    select_all: bool = False
    excluded_entry_ids: list[int] = Field(default_factory=list)
    q: str | None = None
    account_id: int | None = None
    date_from: Date | None = None
    date_to: Date | None = None
    amount_min: str | None = None
    amount_max: str | None = None
    kind: EntryKind | None = None
    label: str | None = None


class LedgerSearchBulkLabelRequest(LedgerSearchSelection):
    """Set one label on every selected entry; ``None`` clears it (#0304)."""

    label_id: int | None


class LedgerSearchBulkLabelOut(BaseModel):
    updated_count: int


class LedgerSearchLabelSelectionOut(BaseModel):
    """The selection's common label; ``uniform`` false means mixed labels."""

    uniform: bool
    label_id: int | None = None


# ---- recurring --------------------------------------------------------------


class RecurringCreateRequest(BaseModel):
    budget_only: bool = False
    label_id: int | None = None
    kind: RecurringKind
    payee_id: int | None = None
    to_account_id: int | None = None
    account_id: int
    amount: str
    frequency: str
    next_date: Date
    remaining_count: int | None = Field(default=None, ge=1)
    memo: str | None = None


class RecurringUpdateRequest(BaseModel):
    budget_only: bool | None = None
    label_id: int | None = None
    kind: RecurringKind | None = None
    payee_id: int | None = None
    to_account_id: int | None = None
    account_id: int | None = None
    amount: str | None = None
    frequency: str | None = None
    next_date: Date | None = None
    remaining_count: int | None = None
    memo: str | None = None
    active: bool | None = None
    # Applied only when present: ``None`` clears the label (#0304).


class RecurringSkipRequest(BaseModel):
    """Which unrecorded occurrences to skip and advance past.

    ``earliest`` skips just the current (earliest pending) occurrence; ``overdue``
    skips every pending occurrence due before today. Both advance the series'
    pointer to the next occurrence afterwards.
    """

    mode: Literal["earliest", "overdue"]


class RecurringEnterRequest(BaseModel):
    """The Enter-in-ledger payload — a manual ledger row for the current
    occurrence, each field overridable for this occurrence only.

    ``amount`` is the positive magnitude the user typed; the row's sign is
    derived from the series' kind (bill negative, deposit positive) in the
    service. ``label_id`` is the ledger row's own label: absent takes the
    series' label, ``None`` leaves the row unlabelled. ``account_id`` may differ
    from the series' account for this occurrence only.
    """

    account_id: int
    date: Date
    amount: str
    payee_id: int | None = None
    memo: str | None = None
    check_num: str | None = None
    label_id: int | None = None


class FrequencyOption(BaseModel):
    """One selectable frequency for the create/edit form's dropdown.

    ``months`` / ``days`` encode the per-occurrence step (see
    ``app.cadence.end_step``) so the client can project a finite series' end
    date without re-implementing cadence. At most one is non-zero.
    """

    key: str
    label: str
    months: int = 0
    days: int = 0


class RecurringGridRow(BaseModel):
    """One row of the Bills grid / the create-edit form payload.

    ``amount`` (the series) and ``scheduled_amount`` (the current occurrence's
    effective amount) are positive magnitudes; the sign is implied by ``kind``
    (bill negative, deposit positive). ``amount_overridden`` says the current
    occurrence has its own amount, so the two differ (#0321).
    """

    budget_only: bool = False
    label_id: int | None = None

    id: int
    kind: str
    payee: str
    payee_id: int | None = None
    to_account_id: int | None = None
    account_id: int
    account_name: str | None = None
    amount: str
    frequency: str
    frequency_label: str
    next_date: Date
    anchor_day: int | None = None
    remaining_count: int | None = None
    memo: str | None = None
    active: bool = True
    label: LabelOut | None = None
    # current (earliest pending) occurrence
    due_date: Date | None = None
    occurrence_status: str | None = None
    scheduled_amount: str | None = None
    amount_overridden: bool = False
    overdue_days: int = 0
    # last paid — the most recent posted/entered ledger date (money that moved)
    last_posted: Date | None = None
    liveness: str = "active"


class RecurringOccurrenceOut(BaseModel):
    """One upcoming occurrence of a series (#0319).

    ``amount`` is the positive effective amount — the override when
    ``overridden``, else the series amount. ``pending`` marks the current
    occurrence, the one Enter and Skip act on.
    """

    due_date: Date
    amount: str
    overridden: bool
    pending: bool


class RecurringOccurrencesOut(BaseModel):
    """A series' next occurrences, soonest first, with its series amount."""

    item_id: int
    series_amount: str
    occurrences: list[RecurringOccurrenceOut]


class OccurrenceAmountEdit(BaseModel):
    """Set one occurrence's amount; ``null`` (or the series amount) clears it."""

    due_date: Date
    amount: str | None = None


class OccurrenceAmountsRequest(BaseModel):
    """A batch of occurrence amount edits, applied in one transaction."""

    overrides: list[OccurrenceAmountEdit] = Field(min_length=1)


class OverrideImpactOut(BaseModel):
    """The overrides a proposed schedule change would discard."""

    discarded_count: int
    discarded_dates: list[Date]


# ---- import from Microsoft Money (Phase 4) -----------------------------------


class ImportMoneySeries(BaseModel):
    """One live scheduled series extracted from a ``.mny`` file.

    ``amount`` is the positive scheduled magnitude (Decimal string); the sign
    is implied by ``kind``. ``long_unpaid`` is informational — the series is
    scheduled but has not posted in a long time (a commitment on the books,
    not active spending).
    """

    kind: RecurringKind
    payee: str
    amount: str
    frequency: str
    frequency_label: str
    next_due: Date
    last_posted: Date | None = None
    long_unpaid: bool = False
    money_account: str


class ImportMoneyAccount(BaseModel):
    """One distinct Money account and what it schedules.

    ``reused_account_id`` is the app account the Money account will resolve to:
    an existing same-named app account when one exists (reuse), else ``None``
    (the commit will create a new one). Computed server-side so the wizard
    never supplies a mapping. ``posting_count`` is how many real register
    rows (posted history) that Money account carries.
    """

    name: str
    bill_count: int = 0
    deposit_count: int = 0
    posting_count: int = 0
    reused_account_id: int | None = None


class ImportMoneyParseResponse(BaseModel):
    """The preview from parsing a ``.mny``.

    ``parse_id`` is a short-lived handle the commit step consumes; it refers to
    the cached parsed series server-side, so the password (and the uploaded
    file) never need to be sent again. ``register_count`` is the total number
    of real posted transactions that a commit will import as ledger history.
    """

    parse_id: str
    accounts: list[ImportMoneyAccount]
    series: list[ImportMoneySeries]
    bill_count: int = 0
    deposit_count: int = 0
    register_count: int = 0
    label_sources: list[str] = Field(default_factory=list)
    label_defaults: dict[str, str | None] = Field(default_factory=dict)
    label_conflicts: list[str] = Field(default_factory=list)


class ImportMoneyCommitRequest(BaseModel):
    """Commit a parsed ``.mny`` with optional source-path -> label-name mapping.

    Account resolution is automatic on the server (reuse a same-named app
    account, else create), so there is no client-supplied account mapping.
    Omit ``label_mapping`` for native category labels; an explicit mapping leaves
    unmapped postings unlabelled. Null values disable individual source paths.
    """

    parse_id: str
    label_mapping: dict[str, str | None] | None = None


class ImportMoneyCommitAccount(BaseModel):
    money_account: str
    account_id: int
    created: bool = False
    created_count: int = 0
    ledger_inserted_count: int = 0


class ImportMoneyCommitResponse(BaseModel):
    created_count: int = 0
    ledger_entries_inserted: int = 0
    accounts: list[ImportMoneyCommitAccount] = Field(default_factory=list)


class ImportMoneyStatus(BaseModel):
    imported: bool
    filename: str | None = None
    imported_at: datetime | None = None
    summary: ImportMoneyCommitResponse | None = None


# ``LedgerEntryOut.label`` references ``LabelOut`` (defined above this file's first
# use below); rebuild resolves the forward reference at import time.
LedgerEntryOut.model_rebuild()


# ---- cash flow forecast (feature #0027 / story #0028) ------------------------


class ForecastSpan(BaseModel):
    """Inclusive start/end of the requested forecast span."""

    start: Date
    end: Date


class ForecastTransaction(BaseModel):
    """One projected occurrence landing in the span (not entered/skipped).

    ``amount`` is signed (bill negative, deposit positive). ``item_id`` +
    ``due_date`` identify the occurrence for grid actions: skip goes to
    ``POST /api/recurring/{item_id}/skip`` (#0030), and hide scopes by series
    (``item_id``) or single occurrence (#0033). ``projection_date`` is today
    for overdue occurrences and the due date otherwise (#0385).
    """

    item_id: int
    kind: str  # RecurringKind: bill | deposit
    due_date: Date
    projection_date: Date
    amount: str
    payee: str
    account_id: int
    account_name: str


class ForecastDailyBalance(BaseModel):
    """The account's forecast balance on one calendar day."""

    date: Date
    balance: str


class ForecastAccountSeries(BaseModel):
    """Per-account daily balance across the whole span.

    ``current_balance`` is opening + posted ledger (the balance as of today); each
    ``daily`` balance adds the running effect of that account's projected
    transactions (#0028). ``kind`` is the account kind: ``"bank"``
    (checking/savings, a cash-flow line on the chart) or ``"credit"`` (a credit
    card; configured cards are a two-payoff cash-flow line stepping DOWN from $0
    to the amount owed, and unconfigured cards stay flat at the current-day
    balance).
    """

    account_id: int
    account_name: str
    kind: str = "bank"
    current_balance: str
    daily: list[ForecastDailyBalance] = Field(default_factory=list)


class ForecastResponse(BaseModel):
    """``GET /api/forecast?start=&end=`` — the single projection everything
    forward-looking reads from (feature #0027).

    ``transactions`` is the flat list of projected occurrences (grid source,
    #0030). ``accounts`` holds one daily balance series per bank account; the
    aggregate area fill and the account on/off toggles are computed client-side
    from these (#0029, #0032), so toggling an account never needs a refetch.
    """

    span: ForecastSpan
    transactions: list[ForecastTransaction] = Field(default_factory=list)
    accounts: list[ForecastAccountSeries] = Field(default_factory=list)


# ---- AI Chat (feature #0044) --------------------------------------------------


class AgentToolSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query_financial_data_enabled: bool | None = None
    sandbox_backend: Literal["pyodide", "pyvisor"] | None = None


class SandboxBackendOut(BaseModel):
    """One sandbox backend's availability, computed per request (#0398)."""

    backend: Literal["pyodide", "pyvisor"]
    available: bool
    unavailable_reason: str | None = None
    # For pyodide: which local host would run it (``electron`` or ``deno``).
    host: str | None = None


class AgentToolSettingsOut(BaseModel):
    query_financial_data_enabled: bool = True
    query_financial_data_available: bool = False
    query_financial_data_unavailable_reason: str | None = None
    # The stored choice, and what a turn would actually use: Pyvisor when it is
    # chosen and configured, otherwise Pyodide (#0419).
    sandbox_backend: Literal["pyodide", "pyvisor"] = "pyodide"
    sandbox_backend_effective: Literal["pyodide", "pyvisor"] = "pyodide"
    sandbox_backends: list[SandboxBackendOut] = Field(default_factory=list)


# ---- runtime-editable application settings (feature #0197) -------------------


class SettingDescriptorOut(BaseModel):
    """One editable setting: its value, its bounds, and its default.

    The client is told everything it needs to render and pre-validate the
    control, so no UI hardcodes a default, a unit, or a bound that the server
    would then have to keep in step with it. ``editable`` is resolved for *this*
    requester: a ``write_gated`` setting is not editable for a ReadOnly viewer,
    and the UI renders it read-only rather than offering a control whose save
    would be refused.
    """

    name: str
    label: str
    group: Literal["general", "ai", "advanced"]
    kind: Literal[
        "text",
        "timezone",
        "url",
        "integer",
        "decimal",
        "seconds",
        "boolean",
        "model",
        "effort",
    ]
    #: Numbers and booleans keep their JSON type; decimals serialize as strings
    #: so an exact price never round-trips through a binary float.
    value: bool | int | str
    default: bool | int | str
    help: str
    #: ``file`` when the value belongs to the open database, ``app`` when it is
    #: in the app-wide settings file (#0425).
    scope: Literal["file", "app"] = "app"
    units: str | None = None
    minimum: str | None = None
    maximum: str | None = None
    exclusive_minimum: bool = False
    allow_empty: bool = False
    empty_means: str | None = None
    editable: bool = True
    disabled_reason: str | None = None
    write_gated: bool = False


class ApplicationSettingsOut(BaseModel):
    settings: list[SettingDescriptorOut]


class CodexLoginOut(BaseModel):
    verification_url: str
    user_code: str
    expires_at: datetime


class CodexStatusOut(BaseModel):
    state: Literal["signed_out", "pending", "signed_in", "failed"]
    mode: Literal["none", "api_key", "chatgpt"]
    reason: str | None = None
    code_expires_at: datetime | None = None


class ModelOptionOut(BaseModel):
    """One model the Codex provider serves (#0330). ``efforts`` empty = unknown."""

    id: str
    display_name: str
    description: str | None = None
    efforts: list[str]
    default_effort: str | None = None


class ModelCatalogOut(BaseModel):
    """What the model and effort selects are filled from. Never a credential.

    ``available`` false means the list could not be fetched; ``problem`` says
    why and the fields fall back to free text. ``defaults`` maps each model and
    effort setting to what an empty choice sends (``None``: the provider's own).
    """

    available: bool
    source_kind: Literal["codex", "custom"] = "codex"
    problem: str | None = None
    source: str | None = None
    defaults: dict[str, str | None]
    fallback_efforts: list[str]
    models: list[ModelOptionOut]


class ApplicationSettingsUpdate(RootModel[dict[str, object]]):
    """A partial settings write: ``{name: value}`` for the names being changed.

    Deliberately untyped per field. Every value is validated by
    :func:`app.runtime_settings.coerce_updates`, which owns the bounds the read
    contract publishes, so a second set of constraints declared here could only
    drift from the first. An unknown name is rejected there too, by name.
    """

    root: dict[str, object]


class SettingReportOut(BaseModel):
    """One row of the read-only System tab (#0202). Never carries a secret."""

    name: str
    label: str
    group: str
    value: str | None = None
    source: str
    editable: bool
    env_var: str | None = None
    note: str | None = None
    ignored_env_value: str | None = None


class DerivedFactOut(BaseModel):
    name: str
    label: str
    value: str
    detail: str | None = None


class SystemConfigurationOut(BaseModel):
    """The whole non-secret configuration, read live on each request."""

    settings: list[SettingReportOut]
    derived: list[DerivedFactOut]


# ---- agent memories, read-only (story #0203) --------------------------------


class MemoryOut(BaseModel):
    """One remembered fact, as the Settings Memories tab shows it."""

    id: int
    content: str
    kind: str
    importance: int
    created_at: datetime
    #: The chat session the memory was written from, when it still exists. The
    #: FK is ``ON DELETE SET NULL``, so a deleted origin renders as a row
    #: without a link rather than a broken one.
    origin_session_id: int | None = None
    origin_session_title: str | None = None


class MemoryPageOut(BaseModel):
    items: list[MemoryOut]
    total: int
    limit: int
    offset: int


class BackupsOut(BaseModel):
    """Whether automatic backups are available, and the newest one (#0457)."""

    available: bool
    latest: str | None = None


class IdentityOut(BaseModel):
    """The resolved requester identity (feature #0183).

    Deliberately narrow: the display name, the role, and whether an identity was
    asserted at all. The tailnet login, the raw header values, and the configured
    role map are never returned.
    """

    display_name: str
    role: str
    asserted: bool


class ChatSessionCreate(BaseModel):
    title: str | None = None
    search_enabled: bool = True
    tools_enabled: bool = True


class ChatSessionUpdate(BaseModel):
    """Partial chat-session update (title and/or toggles)."""

    title: str | None = None
    search_enabled: bool | None = None
    tools_enabled: bool | None = None


class ChatSessionOut(BaseModel):
    id: int
    uid: uuid.UUID
    title: str | None = None
    search_enabled: bool = True
    #: Whether the Codex provider has hosted search; when not, the toggle is
    #: inert and ``search_unavailable_reason`` says why (#0329).
    search_available: bool = True
    search_unavailable_reason: str | None = None
    tools_enabled: bool = True
    created_at: datetime
    updated_at: datetime
    message_count: int = 0


class ChatToolCallOut(BaseModel):
    """One audited agent-tool invocation (read or write)."""

    id: int
    session_id: int
    tool_name: str
    args: dict[str, object]
    kind: str  # read | write | search | page_read | report
    safety_verdict: str
    human_decision: str  # approval | policy_approval | denied | timeout | none
    approval_selection: dict[str, object] | None = None
    executed: bool
    terminal_status: str
    error_code: str | None = None
    created_at: datetime


class ChatMessageSend(BaseModel):
    # Text may be empty when the message carries attachments (#0414).
    content: str = ""
    playbook_id: uuid.UUID | None = None
    playbook_account_id: int | None = Field(default=None, gt=0)
    upload_ids: list[int] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _text_or_attachments(self) -> ChatMessageSend:
        if not self.content.strip() and not self.upload_ids:
            raise ValueError("a message needs text or an attachment")
        return self


class ChatUploadOut(BaseModel):
    """A file the user attached to a chat (#0413)."""

    id: int
    session_id: int
    # Null until the upload is sent with a message (#0414).
    message_id: int | None = None
    # The cleaned name, and the workspace path the agent sees.
    name: str
    path: str
    media_type: str
    size_bytes: int
    sha256: str
    # ``ofx`` when the Import action can take this file (#0417).
    importable: str | None = None
    # Whether the active sandbox can open it; on Pyvisor it cannot (#0420).
    in_sandbox: bool = True
    sandbox_notice: str | None = None
    # For a statement: set when it, or its account and dates, was imported
    # before (#0417).
    import_warning: str | None = None
    created_at: datetime


class WebCitationOut(BaseModel):
    url: str
    title: str
    start_index: int = Field(ge=0)
    end_index: int = Field(ge=0)


class ChatMessageOut(BaseModel):
    web_citations: list[WebCitationOut] | None = None
    # Files sent with a user message (#0414).
    uploads: list[ChatUploadOut] = Field(default_factory=list)
    id: int
    turn_id: int | None = None
    role: ChatRole
    content: str
    # The within-turn activity trail (#0051), only on assistant messages with
    # tool activity; null otherwise.
    activity: list[dict[str, object]] | None = None
    created_at: datetime


class ChatTurnOut(BaseModel):
    id: int
    session_id: int
    status: str
    error_code: str | None = None
    created_at: datetime
    updated_at: datetime


class BudgetRowOut(BaseModel):
    direction: Literal["outflow", "inflow"]
    label_id: int | None
    label_name: str
    color: str | None
    reference_amount: str
    planned: str
    actual: str
    variance: str
    actual_count: int


class BudgetExceptionOut(BaseModel):
    item_id: int
    payee: str
    direction: Literal["outflow", "inflow"]
    label_id: int | None
    reasons: list[Literal["one_time", "finite_series", "overdue_pending"]]
    due_date: Date | None
    remaining_count: int | None
    reference_occurrences: int
    reference_amount: str


class BudgetOneTimeOut(BaseModel):
    item_id: int
    label_id: int | None
    payee: str
    direction: Literal["outflow", "inflow"]
    due_date: Date
    amount: str


class BudgetTotals(BaseModel):
    planned: str
    actual: str
    variance: str


class BudgetResponse(BaseModel):
    label_filter: int | Literal["unlabelled"] | None = None
    as_of: Date
    start: Date
    end: Date
    reference_start: Date
    reference_end: Date
    basis: Literal["current_plan_scaled_by_days"] = "current_plan_scaled_by_days"
    refund_policy: Literal["positive_refunds_are_inflows"] = (
        "positive_refunds_are_inflows"
    )
    variance_policy: Literal["actual_minus_planned"] = "actual_minus_planned"
    rows: list[BudgetRowOut]
    one_time: list[BudgetOneTimeOut]
    outflows: BudgetTotals
    inflows: BudgetTotals
    exceptions: list[BudgetExceptionOut]
