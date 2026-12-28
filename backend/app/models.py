"""SQLAlchemy 2 typed ORM models for the midinero domain.

The schema is pre-1.0: freely destroyable and recreated (see
``docs/architecture.md``). Money is always ``Decimal`` here and ``NUMERIC`` in
Postgres — never a floating-point column.

Tables:

* ``accounts`` — bank/credit-card/HELOC accounts the user manages.
* ``heloc_snapshots`` — dated lender-reported HELOC facts (amount due, payoff,
  interest totals, late fees) that the OFX export cannot reconstruct.
* ``account_identifiers`` — a source account's natural key (routing + account
  number for bank; account number for credit), the binding target for imports.
* ``imports`` — one row per committed ledger import, recording insert/skip counts.
* ``money_import_record`` — singleton recording the database's one Money import.
* ``ledger_entries`` — the running ledger; each row is a dated, signed amount.
* ``ledger_import_overrides`` — full-original-row snapshots for imported entries
  that have been edited (absence means an imported row has NOT been edited).
* ``payees`` / ``labels`` — normalized, case-insensitive autocomplete lists.
  Each label carries a ``color`` (a CSS hex string) so the UI can render it as a
  small outline pill; labels created without an explicit color are auto-assigned
  ``LABEL_PALETTE[id % len(LABEL_PALETTE)]``. A ledger entry and a recurring
  series each carry at most one label (``label_id``, #0304).
* ``recurring_items`` — bill & deposit series (the schedule).
* ``recurring_occurrences`` — the concretes one row per scheduled instance.
* ``recurring_occurrence_overrides`` — a future occurrence's own amount, keyed
  by ``(item_id, due_date)`` (#0318).
* ``ledger_occurrence_links`` — ledger-entry to occurrence reconciliation links.
* ``chat_sessions`` / ``chat_turns`` / ``chat_messages`` / ``chat_tool_calls`` —
  the AI Chat conversation store: sessions, durable turn ownership/status,
  messages (with the within-turn ``activity`` trail), and audited tool calls.
* ``memories`` — the agentic-memory store (feature #0044 family): salient
  facts/preferences the agent may ``remember`` and recall across sessions with
  ``search_memories``, through the ``memories_fts`` full-text index (#0327).
* ``grid_layouts`` — each data grid's saved column order, hidden columns and
  widths, one row per grid, kept with these books (#0437).
"""

from __future__ import annotations

import enum
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.columns import ExactDecimal, Money
from app.memory import (
    MEMORY_IMPORTANCE_MAX,
    MEMORY_KINDS,
    MEMORY_MAX_LENGTH,
)

__all__ = [
    "MEMORY_IMPORTANCE_MAX",
    "MEMORY_KINDS",
    "MEMORY_MAX_LENGTH",
]
from app.db import Base

# Interest rates are exact decimals but they are not money, so they keep their
# own scale rather than money's two places (#0302). Six is what a lender quotes:
# 0.062500 is 6.25%, and an APR is never finer.
RATE_SCALE = 6


def _utcnow() -> datetime:
    """The timestamp an ORM-written row carries.

    SQLite's ``CURRENT_TIMESTAMP`` has one-second resolution, and chat recency,
    durable turn ownership and ledger ordering all sort on these columns — two
    rows written inside the same second would tie, and the order would fall
    back to whatever the plan happened to produce (#0303). The ``server_default``
    stays for anything inserted outside the ORM; this is what the ORM uses, and
    it carries microseconds.

    Stored as naive UTC, which is what ``CURRENT_TIMESTAMP`` also produces.
    """
    return datetime.now(UTC)


def _values(enum_cls: type[enum.Enum]) -> list[str]:
    """Use each enum member's ``.value`` as the stored DB string."""
    return [member.value for member in enum_cls]


class AccountKind(enum.StrEnum):
    CHECKING = "checking"
    SAVINGS = "savings"
    CREDIT = "credit"
    # A home-equity line of credit (feature #0175): a revolving debt facility
    # that carries the *same* signed-balance convention as ``CREDIT`` — debt is
    # negative, a draw is negative, a payment is positive.
    HELOC = "heloc"


class IdentifierKind(enum.StrEnum):
    BANK = "bank"
    CREDIT = "credit"


class EntrySource(enum.StrEnum):
    MANUAL = "manual"
    IMPORTED = "imported"
    MONEY_IMPORTED = "money_imported"


class EntryKind(enum.StrEnum):
    """How a ledger row's sign was determined (issue #0037).

    ``MANUAL`` is the default for legacy/imported rows: the amount is stored
    verbatim (its sign is whatever the source carried). ``WITHDRAWAL`` and
    ``DEPOSIT`` are entered unsigned and signed by the backend (negative / money
    out, positive / money in). ``TRANSFER`` marks one half of a double entry —
    two linked rows (a :class:`Transfer`) that must always be edited/deleted as
    a pair so the move between the user's own accounts is never counted as both
    income and expense.
    """

    MANUAL = "manual"
    WITHDRAWAL = "withdrawal"
    DEPOSIT = "deposit"
    TRANSFER = "transfer"


class RecurringKind(enum.StrEnum):
    BILL = "bill"
    DEPOSIT = "deposit"


class OccurrenceStatus(enum.StrEnum):
    PENDING = "pending"
    ENTERED = "entered"
    SKIPPED = "skipped"
    DISMISSED = "dismissed"


class LinkSource(enum.StrEnum):
    AUTO = "auto"
    MANUAL = "manual"


class LinkStatus(enum.StrEnum):
    PROPOSED = "proposed"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[AccountKind] = mapped_column(
        Enum(AccountKind, values_callable=_values, name="account_kind"),
        nullable=False,
    )
    institution_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The account's actual balance immediately before its earliest ledger entry.
    # When an account is seeded with only a window of recent transactions, this
    # captures the pre-window balance so running/current balances stay correct.
    opening_balance: Mapped[Decimal] = mapped_column(
        Money(), nullable=False, default=Decimal("0"), server_default="0"
    )
    # Credit-card statement-cycle fields (nullable; only meaningful for CREDIT
    # accounts). ``statement_close_day`` is the day-of-month the statement
    # closes (1–31); ``payment_due_day`` the day-of-month payment is due
    # (1–31). Days 1–28 are exact; 29–31 mean "last day of the month" (clamped
    # per-month in the forecast, so a card closing on the month-end configures 31).
    # Optional: a card without them keeps the flat forecast line.
    statement_close_day: Mapped[int | None] = mapped_column(nullable=True)
    payment_due_day: Mapped[int | None] = mapped_column(nullable=True)
    # The credit account's authoritative balance as reported by the bank's last
    # QFX import (LEDGERBAL), plus its as-of date (DTASOF). Recorded only for
    # credit imports; nullable. This is the forecast anchor for a card's
    # two-payoff line, distinct from the ledger-derived ``AccountOut.current_balance``.
    statement_balance: Mapped[Decimal | None] = mapped_column(Money(), nullable=True)
    statement_balance_asof: Mapped[date | None] = mapped_column(Date, nullable=True)
    # HELOC facility *terms* (feature #0175; nullable, only meaningful for a
    # ``HELOC`` account). ``credit_limit`` is the facility's total line and
    # ``interest_rate`` its current annual percentage rate — both are current
    # terms of the account, not dated lender snapshots, and both are
    # non-negative. Availability and utilization are *derived* from the signed
    # ledger balance and ``credit_limit`` (``app/heloc.py``) and are never
    # stored.
    credit_limit: Mapped[Decimal | None] = mapped_column(Money(), nullable=True)
    interest_rate: Mapped[Decimal | None] = mapped_column(
        ExactDecimal(RATE_SCALE), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint(
            "credit_limit IS NULL OR credit_limit >= 0",
            name="ck_accounts_credit_limit_non_negative",
        ),
        CheckConstraint(
            "interest_rate IS NULL OR interest_rate >= 0",
            name="ck_accounts_interest_rate_non_negative",
        ),
    )


class HelocSnapshot(Base):
    """One dated set of lender-reported HELOC facts (feature #0175).

    These are the figures a lender publishes on its account-details page and
    that the OFX export cannot reconstruct: what is due next, what payoff the
    lender would accept, interest totals, and late fees. Every monetary column
    is **nullable and independently optional** — the lender (or the user) may
    supply only part of the set — and every supplied value is non-negative.

    A snapshot is a *fact as of a stated date*, never a derivation and never a
    second source for the balance: ``balance`` stays owned by
    ``opening_balance + sum(ledger_entries.amount)``, and available credit and
    utilization stay owned by the pure derivations in ``app/heloc.py``. Saving
    new lender figures appends another row rather than rewriting history, so
    ``as_of`` ordering recovers both the latest values and what was reported
    before.
    """

    __tablename__ = "heloc_snapshots"
    __table_args__ = (
        Index("ix_heloc_snapshots_account_asof", "account_id", "as_of", "id"),
        CheckConstraint(
            "amount_due IS NULL OR amount_due >= 0",
            name="ck_heloc_amount_due_non_negative",
        ),
        CheckConstraint(
            "payoff_amount IS NULL OR payoff_amount >= 0",
            name="ck_heloc_payoff_amount_non_negative",
        ),
        CheckConstraint(
            "interest_ytd IS NULL OR interest_ytd >= 0",
            name="ck_heloc_interest_ytd_non_negative",
        ),
        CheckConstraint(
            "interest_prior_year IS NULL OR interest_prior_year >= 0",
            name="ck_heloc_interest_prior_year_non_negative",
        ),
        CheckConstraint(
            "late_fees IS NULL OR late_fees >= 0",
            name="ck_heloc_late_fees_non_negative",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False
    )
    # The date the lender reported these figures — what the UI labels them with.
    as_of: Mapped[date] = mapped_column(Date, nullable=False)
    amount_due: Mapped[Decimal | None] = mapped_column(Money(), nullable=True)
    next_due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    payoff_amount: Mapped[Decimal | None] = mapped_column(Money(), nullable=True)
    # The date through which ``payoff_amount`` is good (the lender quotes a
    # payoff "through" a date because daily interest accrues past it).
    payoff_through_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    interest_ytd: Mapped[Decimal | None] = mapped_column(Money(), nullable=True)
    interest_prior_year: Mapped[Decimal | None] = mapped_column(Money(), nullable=True)
    late_fees: Mapped[Decimal | None] = mapped_column(Money(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )


class AccountIdentifier(Base):
    __tablename__ = "account_identifiers"
    __table_args__ = (
        UniqueConstraint(
            "kind",
            "routing_number",
            "account_number",
            name="uq_identifier_natural_key",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[IdentifierKind] = mapped_column(
        Enum(IdentifierKind, values_callable=_values, name="identifier_kind"),
        nullable=False,
    )
    routing_number: Mapped[str | None] = mapped_column(Text, nullable=True)
    account_number: Mapped[str] = mapped_column(Text, nullable=False)
    institution_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )


class ImportBatch(Base):
    """One completed ledger-import action, potentially spanning accounts."""

    __tablename__ = "import_batches"

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    completed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )


class McpAccess(Base):
    """Singleton access state for the container MCP endpoint (#0481)."""

    __tablename__ = "mcp_access"
    __table_args__ = (CheckConstraint("id = 1", name="ck_mcp_access_singleton"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    generation: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    verifier: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)


class MoneyImportRecord(Base):
    """The one completed Money import belonging to this database (#0460)."""

    __tablename__ = "money_import_record"
    __table_args__ = (CheckConstraint("id = 1", name="ck_money_import_singleton"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str | None] = mapped_column(Text, nullable=True)
    imported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )
    summary: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)


class Import(Base):
    __tablename__ = "imports"
    __table_args__ = (Index("ix_imports_sha256", "sha256"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int | None] = mapped_column(
        ForeignKey("import_batches.id", ondelete="CASCADE"), nullable=True
    )
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False
    )
    identifier_id: Mapped[int | None] = mapped_column(
        ForeignKey("account_identifiers.id"), nullable=True
    )
    imported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )
    inserted_count: Mapped[int] = mapped_column(nullable=False, default=0)
    skipped_count: Mapped[int] = mapped_column(nullable=False, default=0)
    # The QFX file's sha256 and its transactions' date span, so a repeat can be
    # warned about before commit (#0417). Null for other sources and older rows.
    sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    first_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_date: Mapped[date | None] = mapped_column(Date, nullable=True)


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    __table_args__ = (
        Index("ix_ledger_account_date_id", "account_id", "date", "id"),
        # Search-path indexes (feature #0069): key-set (date, id) order and
        # amount range. The two pg_trgm GIN indexes that accelerated the
        # substring payee/memo search went with the extension (#0303); a
        # leading-wildcard LIKE is a scan either way, measured at the real row
        # count in docs/database.md.
        Index("ix_ledger_entries_date_id", "date", "id"),
        Index("ix_ledger_entries_amount", "amount"),
        # Dedup key: an account may hold a given FITID only once. Partial so
        # NULL fitids (manual rows) are never constrained.
        Index(
            "uq_ledger_account_fitid",
            "account_id",
            "fitid",
            unique=True,
            sqlite_where=text("fitid IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    label_id: Mapped[int | None] = mapped_column(
        ForeignKey("labels.id", ondelete="SET NULL"), nullable=True
    )
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False
    )
    date: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Money(), nullable=False)
    payee: Mapped[str] = mapped_column(Text, nullable=False)
    payee_id: Mapped[int | None] = mapped_column(ForeignKey("payees.id"), nullable=True)
    memo: Mapped[str | None] = mapped_column(Text, nullable=True)
    check_num: Mapped[str | None] = mapped_column(Text, nullable=True)
    kind: Mapped[EntryKind] = mapped_column(
        Enum(EntryKind, values_callable=_values, name="entry_kind"),
        nullable=False,
        default=EntryKind.MANUAL,
        server_default="manual",
    )
    source: Mapped[EntrySource] = mapped_column(
        Enum(EntrySource, values_callable=_values, name="entry_source"),
        nullable=False,
    )
    fitid: Mapped[str | None] = mapped_column(Text, nullable=True)
    import_id: Mapped[int | None] = mapped_column(
        ForeignKey("imports.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        onupdate=_utcnow,
        nullable=False,
    )


class Transfer(Base):
    """The double entry backing a transfer between two of the user's accounts
    (issue #0037).

    A transfer creates two ``ledger_entries`` rows — one on the From account at
    ``-amount`` and one on the To account at ``+amount``, same date, both
    ``kind=transfer`` — plus one row here linking them. The pair must be edited
    and deleted together (never an orphaned leg) so a move between the user's
    own accounts is never counted as both income and expense. Each leg belongs
    to at most one transfer, hence the unique keys.
    """

    __tablename__ = "transfers"

    id: Mapped[int] = mapped_column(primary_key=True)
    from_entry_id: Mapped[int] = mapped_column(
        ForeignKey("ledger_entries.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    to_entry_id: Mapped[int] = mapped_column(
        ForeignKey("ledger_entries.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )


class LedgerImportOverride(Base):
    __tablename__ = "ledger_import_overrides"

    id: Mapped[int] = mapped_column(primary_key=True)
    ledger_entry_id: Mapped[int] = mapped_column(
        ForeignKey("ledger_entries.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    original_amount: Mapped[Decimal] = mapped_column(Money(), nullable=False)
    original_date: Mapped[date] = mapped_column(Date, nullable=False)
    original_payee: Mapped[str] = mapped_column(Text, nullable=False)
    original_memo: Mapped[str | None] = mapped_column(Text, nullable=True)
    original_check_num: Mapped[str | None] = mapped_column(Text, nullable=True)
    original_fitid: Mapped[str | None] = mapped_column(Text, nullable=True)


class Payee(Base):
    __tablename__ = "payees"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )


# Curated, screen-readable (reasonably dark) hex colors for label pills. Labels
# are rendered as outline-only pills (colored text + 1px border, no fill), so
# these are chosen to stay legible on the white surface. A label created without
# an explicit color is assigned ``LABEL_PALETTE[id % len(LABEL_PALETTE)]`` by the
# repository. ``LABEL_PALETTE[0]`` is also the column's ``server_default`` so raw
# inserts never violate NOT NULL.
LABEL_PALETTE = [
    "#2563eb",
    "#7c3aed",
    "#059669",
    "#d97706",
    "#dc2626",
    "#0891b2",
    "#4f46e5",
    "#b45309",
]


class Label(Base):
    __tablename__ = "labels"
    # Case-insensitive tag-name resolution for the ledger-search tag filter
    # (feature #0069). Plain rather than an index on ``lower(name)`` since
    # #0303: `lower` is overridden per connection to fold Unicode (app/db.py),
    # and an index whose stored keys depend on an application-defined function
    # is wrong for anything that opens the file without it. A tag table holds
    # dozens of rows, so the scan this costs is not measurable.
    __table_args__ = (Index("ix_labels_name", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    # CSS hex color (``#rrggbb``) used to render this label as an outline pill.
    # ``server_default`` makes the NOT NULL column backfill-safe at migration
    # time; the *cycling* palette default is applied in the repository so it can
    # depend on the freshly-assigned ``id``.
    color: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=LABEL_PALETTE[0]
    )
    # Durable user preference for inclusion on the Budget page's chart.
    # Enabled is both the ORM and database default so every creation path,
    # including raw inserts, has the same invariant.
    spending_visible: Mapped[bool] = mapped_column(
        nullable=False, default=True, server_default="true"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )


class RecurringItem(Base):
    """A bill or deposit **series** (the schedule), not a single payment.

    Liveness is never stored here — it is derived from occurrences and ledger
    history (see :mod:`app.cadence.liveness`). ``amount`` is positive and the
    sign is implied by ``kind`` (bill negative, deposit positive).
    """

    __tablename__ = "recurring_items"
    __table_args__ = (
        Index("ix_recurring_active_kind_next", "active", "kind", "next_date"),
        CheckConstraint(
            "to_account_id IS NOT NULL OR payee_id IS NOT NULL",
            name="ck_recurring_payee",
        ),
        CheckConstraint(
            "to_account_id IS NULL OR (to_account_id != account_id AND kind = 'bill' AND budget_only = 0)",
            name="ck_recurring_transfer",
        ),
        CheckConstraint(
            "budget_only IN (0, 1) AND (budget_only = 0 OR kind = 'bill')",
            name="ck_budget_only_bill",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    label_id: Mapped[int | None] = mapped_column(
        ForeignKey("labels.id", ondelete="SET NULL"), nullable=True
    )
    kind: Mapped[RecurringKind] = mapped_column(
        Enum(RecurringKind, values_callable=_values, name="recurring_kind"),
        nullable=False,
    )
    budget_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    payee_id: Mapped[int | None] = mapped_column(ForeignKey("payees.id"), nullable=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False
    )
    to_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id"), nullable=True
    )
    amount: Mapped[Decimal] = mapped_column(Money(), nullable=False)
    frequency: Mapped[str] = mapped_column(Text, nullable=False)
    next_date: Mapped[date] = mapped_column(Date, nullable=False)
    anchor_day: Mapped[int | None] = mapped_column(nullable=True)
    remaining_count: Mapped[int | None] = mapped_column(nullable=True)
    memo: Mapped[str | None] = mapped_column(Text, nullable=True)
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        onupdate=_utcnow,
        nullable=False,
    )


class RecurringOccurrence(Base):
    """One scheduled instance of a series (a concrete due date + amount).

    ``(item_id, seq)`` is unique — ``seq`` is the ordinal within the series.
    The current (earliest pending) occurrence is the "advance pointer"; future
    rows are materialized lazily to a horizon by the service. ``ledger_entry_id``
    is the direct pointer set when the occurrence is entered; the full
    reconciliation history lives in ``ledger_occurrence_links``.

    ``scheduled_amount`` is null while the occurrence is pending — its amount is
    its override or the series amount — and is written once, when it is entered,
    accepted or skipped, as the record of what it was due at (#0318).
    """

    __tablename__ = "recurring_occurrences"
    __table_args__ = (
        UniqueConstraint("item_id", "seq", name="uq_occurrence_item_seq"),
        Index("ix_occurrence_item_status_due", "item_id", "status", "due_date"),
        CheckConstraint(
            "(status = 'pending') = (scheduled_amount IS NULL)",
            name="ck_occurrence_amount_recorded_when_resolved",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(
        ForeignKey("recurring_items.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    scheduled_amount: Mapped[Decimal | None] = mapped_column(Money(), nullable=True)
    status: Mapped[OccurrenceStatus] = mapped_column(
        # SQLite does not enforce VARCHAR widths; resolved states may grow (#0380).
        Enum(
            OccurrenceStatus,
            values_callable=_values,
            name="occurrence_status",
            length=None,
        ),
        nullable=False,
        default=OccurrenceStatus.PENDING,
    )
    # SET NULL, not NO ACTION: deleting a ledger entry must never be refused by
    # this pointer. The accept path substitutes the surviving row in first, so
    # the null is only reached by a path that really is discarding the link
    # (#0235).
    ledger_entry_id: Mapped[int | None] = mapped_column(
        ForeignKey("ledger_entries.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )


class RecurringOccurrenceOverride(Base):
    """One future occurrence's own positive amount (#0318).

    Keyed by ``(item_id, due_date)``: the date is what the user edits, and it
    survives enter and skip unchanged. A row exists only for a date the series
    still projects — a schedule change discards the rows it strands, and
    resolving the occurrence moves the amount into its ``scheduled_amount``.
    """

    __tablename__ = "recurring_occurrence_overrides"
    __table_args__ = (
        UniqueConstraint("item_id", "due_date", name="uq_occurrence_override_date"),
        CheckConstraint("amount > 0", name="ck_occurrence_override_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(
        ForeignKey("recurring_items.id", ondelete="CASCADE"), nullable=False
    )
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Money(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        onupdate=_utcnow,
        nullable=False,
    )


class LedgerOccurrenceLink(Base):
    """Reconciliation link between a ledger entry and an occurrence.

    ``source`` is ``auto`` (proposed by the matcher, Phase 5) or ``manual``
    (accepted directly, Phase 3). ``status`` is the link state machine:
    ``proposed`` -> ``accepted`` | ``rejected``, and a proposal that loses its
    occurrence to another becomes ``superseded``. At most one **accepted** link
    may exist per ledger entry, and at most one **proposed** link per occurrence
    (#0440), each a partial unique index.
    """

    __tablename__ = "ledger_occurrence_links"
    __table_args__ = (
        Index(
            "uq_link_ledger_accepted",
            "ledger_entry_id",
            unique=True,
            sqlite_where=text("status = 'accepted'"),
        ),
        Index(
            "uq_link_occurrence_proposed",
            "occurrence_id",
            unique=True,
            sqlite_where=text("status = 'proposed'"),
        ),
        Index("ix_link_occurrence", "occurrence_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ledger_entry_id: Mapped[int] = mapped_column(
        ForeignKey("ledger_entries.id", ondelete="CASCADE"), nullable=False
    )
    occurrence_id: Mapped[int] = mapped_column(
        ForeignKey("recurring_occurrences.id"), nullable=False
    )
    source: Mapped[LinkSource] = mapped_column(
        Enum(LinkSource, values_callable=_values, name="link_source"),
        nullable=False,
    )
    status: Mapped[LinkStatus] = mapped_column(
        Enum(LinkStatus, values_callable=_values, name="link_status"),
        nullable=False,
        default=LinkStatus.PROPOSED,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )


class LedgerEntryLink(Base):
    """Reconciliation link between an imported ledger entry and the **manual**
    ledger entry it is the bank's record of (issue #0035).

    ``imported_entry_id`` is the QFX/OFX imported row (the bank's values);
    ``manual_entry_id`` is the manually-entered row the import reconciles to.
    This is a ledger-entry<->ledger-entry match, distinct from
    :class:`LedgerOccurrenceLink` (entry<->occurrence). ``source`` is ``auto``
    (proposed by the matcher at import) and ``status`` follows
    ``proposed`` -> ``accepted`` | ``rejected``. On **accept** the manual entry
    is deleted (the imported row carries the real money, so nothing is
    double-counted); ``manual_entry_id`` is detached (set null) first so the
    link survives as the accepted marker with ``imported_entry_id``. At most one
    ``accepted`` link per imported entry and at most one ``proposed`` link per
    manual entry (partial unique indexes).
    """

    __tablename__ = "ledger_entry_links"
    __table_args__ = (
        Index(
            "uq_entrylink_imported_accepted",
            "imported_entry_id",
            unique=True,
            sqlite_where=text("status = 'accepted'"),
        ),
        Index(
            "uq_entrylink_manual_proposed",
            "manual_entry_id",
            unique=True,
            sqlite_where=text("status = 'proposed'"),
        ),
        Index("ix_entrylink_manual", "manual_entry_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    imported_entry_id: Mapped[int] = mapped_column(
        ForeignKey("ledger_entries.id", ondelete="CASCADE"), nullable=False
    )
    manual_entry_id: Mapped[int | None] = mapped_column(
        ForeignKey("ledger_entries.id", ondelete="CASCADE"), nullable=True
    )
    source: Mapped[LinkSource] = mapped_column(
        Enum(LinkSource, values_callable=_values, name="link_source"),
        nullable=False,
    )
    status: Mapped[LinkStatus] = mapped_column(
        Enum(LinkStatus, values_callable=_values, name="link_status"),
        nullable=False,
        default=LinkStatus.PROPOSED,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )


class ChatRole(enum.StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class ChatTurnStatus(enum.StrEnum):
    ACTIVE = "active"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SUPERSEDED = "superseded"


class ApplicationSettings(Base):
    """The per-file settings singleton: the settings that belong to these books.

    Since #0425 only two settings live here, because they change what one set of
    books means or what may be done with it: ``local_timezone``, the date basis,
    and ``query_financial_data_enabled``, whether the agent may query this file.
    Every other runtime setting is about the machine, the AI provider or the
    person, and lives in the app-wide settings file (:mod:`app.settings_file`),
    so opening another database never changes the provider, a model endpoint,
    the localhost port or the token setting. :mod:`app.runtime_settings` owns
    the validation and the read/write contract for both homes.
    """

    __tablename__ = "application_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_application_settings_singleton"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    query_financial_data_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    # The app's single date basis. `agent_reporting.local_today()` reads this
    # same column, so Python and SQL cannot answer "today" differently (#0190).
    local_timezone: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="America/New_York",
        server_default="America/New_York",
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        onupdate=_utcnow,
        nullable=False,
    )


class ChatSession(Base):
    """One AI Chat conversation (feature #0044).

    ``title`` is derived from the first user message once one exists (null until
    then). ``search_enabled`` is the per-session web-search toggle (AC.10).
    """

    __tablename__ = "chat_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Globally-unique identifier (feature #0070). Every chat session carries a
    # UUID used as the stable, collision-free Pyvisor session id (``chat-<uid>``),
    # so sandboxes never collide across sessions. ``server_default`` backfills
    # pre-existing rows at migration time (0018); the int ``id`` remains the FK
    # target for ``chat_messages``/``chat_tool_calls`` and the API path param.
    uid: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        nullable=False,
        unique=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    search_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    tools_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    # Soft delete: hidden from the UI when True, but the session row, its
    # messages, and its tool-call audit trail are all retained so the data stays
    # available for training. Mirrors ``Memory.archived``.
    archived: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # MCP sessions own tool audits and reports but are outside the chat UI.
    mcp: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        onupdate=_utcnow,
        nullable=False,
    )


class ChatToolPolicy(Base):
    """One reviewed external tool rule. Zero chat scope denotes a durable rule."""

    __tablename__ = "chat_tool_policies"
    __table_args__ = (
        UniqueConstraint("binding", "service_id", "revision", "tool", "chat_scope"),
        CheckConstraint("mode IN ('prompt', 'session', 'always')"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    binding: Mapped[str] = mapped_column(Text)
    service_id: Mapped[str] = mapped_column(Text)
    revision: Mapped[str] = mapped_column(Text)
    tool: Mapped[str] = mapped_column(Text)
    chat_scope: Mapped[int] = mapped_column(Integer, index=True)
    mode: Mapped[str] = mapped_column(Text)


class ChatToolPolicyEvent(Base):
    """Policy changes are independent of model-facing chat history."""

    __tablename__ = "chat_tool_policy_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"), index=True
    )
    change: Mapped[dict[str, object]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ChatTurn(Base):
    """Durable ownership and terminal state for one accepted user turn."""

    __tablename__ = "chat_turns"
    __table_args__ = (Index("ix_chat_turns_session", "session_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[ChatTurnStatus] = mapped_column(
        Enum(ChatTurnStatus, values_callable=_values, name="chat_turn_status"),
        nullable=False,
        default=ChatTurnStatus.ACTIVE,
        server_default="active",
    )
    error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        onupdate=_utcnow,
        nullable=False,
    )


class ChatMessage(Base):
    """One persisted message in a chat session (feature #0044).

    Messages cascade with their session (``ondelete=CASCADE``); the index on
    ``session_id`` backs per-session history reads and the delete cascade.
    """

    __tablename__ = "chat_messages"
    __table_args__ = (Index("ix_chat_messages_session", "session_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False
    )
    turn_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_turns.id", ondelete="CASCADE"), nullable=True
    )
    role: Mapped[ChatRole] = mapped_column(
        Enum(ChatRole, values_callable=_values, name="chat_role"),
        nullable=False,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # The within-turn activity trail (#0051): a structured, ordered list of the
    # turn's tool calls + results (and "Working" bubble summaries), attached
    # to an assistant message so build_history can replay what the agent did into
    # the next turn. Null for user rows and assistant rows with no tool activity;
    # independent of the chat_tool_calls audit table.
    activity: Mapped[list[dict[str, object]] | None] = mapped_column(
        JSON, nullable=True
    )
    web_citations: Mapped[list[dict[str, object]] | None] = mapped_column(
        JSON, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )


class ChatUpload(Base):
    """A file the user attached to a chat (#0413).

    The bytes live in the chat's backend-owned folder under ``uploads/<name>``
    (app/sandbox.py); this row is what the chat shows and a message references.
    ``message_id`` is set when the upload is sent with a message (#0414).
    ``importable`` is ``ofx`` for a statement the Import action can take (#0417).
    Rows cascade with their session; deleting the chat deletes them and the folder.
    """

    __tablename__ = "chat_uploads"
    __table_args__ = (
        UniqueConstraint("session_id", "name", name="uq_chat_upload_name"),
        Index("ix_chat_uploads_message", "message_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_messages.id", ondelete="SET NULL"), nullable=True
    )
    capture_receipt: Mapped[str | None] = mapped_column(Text, unique=True, index=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    media_type: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    importable: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )


class ChatToolCall(Base):
    """One audited agent-tool invocation in a chat session (data tools).

    Every read and write records a row here capturing the tool, its args, the
    kind (read/write), the safety-gate verdict, the human decision, and whether
    the write actually executed. ``executed`` is ``True`` only after an approved
    write commits; reads stay ``False``. Rows cascade with their session
    (``ondelete=CASCADE``) so deleting a session clears its audit trail.
    """

    __tablename__ = "chat_tool_calls"
    __table_args__ = (Index("ix_chat_tool_calls_session", "session_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False
    )
    turn_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_turns.id", ondelete="CASCADE"), nullable=True
    )
    tool_name: Mapped[str] = mapped_column(Text, nullable=False)
    args: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False, default=dict)
    approval_selection: Mapped[dict[str, object] | None] = mapped_column(
        JSON, nullable=True
    )
    # read | write | search | page_read
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    # "allow" | "flag" | "block" | machine-reason code on refusal
    safety_verdict: Mapped[str] = mapped_column(Text, nullable=False)
    # approval | denied | timeout | none
    human_decision: Mapped[str] = mapped_column(
        Text, nullable=False, default="none", server_default="none"
    )
    executed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # pending until the tool reaches one truthful terminal outcome. Kept
    # separate from human_decision/executed so reads and pre-approval failures
    # are distinguishable without changing the immutable submitted arguments.
    terminal_status: Mapped[str] = mapped_column(
        Text, nullable=False, default="pending", server_default="pending"
    )
    error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        onupdate=_utcnow,
        nullable=False,
    )


# ---- agentic memory (feature #0044 family) -----------------------------------
#
# The store's shape — its kind allowlist, length and importance bounds — is
# owned by :mod:`app.memory`, the pure module, and re-exported here.

#: The FTS5 table over ``memories.content`` (#0327). It is created, and kept in
#: step by triggers, in the migration rather than in ``Base.metadata``.
MEMORY_FTS_TABLE = "memories_fts"


PLAYBOOK_FTS_TABLE = "playbooks_fts"


def is_app_fts_table(name: str | None) -> bool:
    """Whether this migration-owned table is an FTS index or its shadow table."""
    return name is not None and any(
        name == table or name.startswith(table + "_")
        for table in (MEMORY_FTS_TABLE, PLAYBOOK_FTS_TABLE)
    )


class Playbook(Base):
    """One stable procedure with a current revision and verification provenance."""

    __tablename__ = "playbooks"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    revision: Mapped[int] = mapped_column(Integer)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    last_verified_revision: Mapped[int | None] = mapped_column(Integer)
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_verified_turn_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_turns.id", ondelete="SET NULL")
    )


class PlaybookRevision(Base):
    """An immutable approved revision. Origin is optional provenance."""

    __tablename__ = "playbook_revisions"

    playbook_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("playbooks.id", ondelete="CASCADE"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    body: Mapped[dict[str, object]] = mapped_column(JSON)
    source_session_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )


class PlaybookDraft(Base):
    """A chat-scoped proposal. Its review token covers one exact draft version."""

    __tablename__ = "playbook_drafts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"), index=True
    )
    source_turn_id: Mapped[int] = mapped_column(
        ForeignKey("chat_turns.id", ondelete="CASCADE")
    )
    playbook_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("playbooks.id", ondelete="CASCADE")
    )
    base_revision: Mapped[int] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer)
    body: Mapped[dict[str, object]] = mapped_column(JSON)
    evidence: Mapped[dict[str, object]] = mapped_column(JSON)
    state: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    review_token: Mapped[str | None] = mapped_column(Text)
    review_binding: Mapped[str | None] = mapped_column(Text)
    saved_playbook_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("playbooks.id", ondelete="SET NULL")
    )
    saved_revision: Mapped[int | None] = mapped_column(Integer)


class Memory(Base):
    """One agentic memory the AI agent may ``remember`` and later recall.

    ``content`` is the durable fact/preference (user-authored or agent-curated),
    indexed by :data:`MEMORY_FTS_TABLE` and ranked by ``bm25``. ``kind`` is a plain ``text`` allowlist
    value (``fact`` | ``preference`` | ``goal``). ``origin_session_id`` records which
    chat session the memory was written from (``ON DELETE SET NULL`` when that
    session is deleted). ``archived`` is a soft delete so a future ``forget``
    hides a memory from search without deleting its row.
    """

    __tablename__ = "memories"

    id: Mapped[int] = mapped_column(primary_key=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(
        Text, nullable=False, default="fact", server_default="fact"
    )
    origin_session_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="SET NULL"), nullable=True
    )
    importance: Mapped[int] = mapped_column(
        nullable=False, default=0, server_default="0"
    )
    archived: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        onupdate=_utcnow,
        nullable=False,
    )


class ChatReport(Base):
    """A chat session's one report (story #0369): its latest revision number.

    Application data, outside the curated reporting views and read-only SQL
    authorizer allowlist. Cascades with its session.
    """

    __tablename__ = "chat_reports"

    __table_args__ = (
        CheckConstraint("current_revision >= 0", name="ck_report_revision"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    current_revision: Mapped[int] = mapped_column(
        nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class ChatReportRevision(Base):
    """One reviewed, stored revision of a report: append-only, capped at 50.

    ``review_findings`` are the safety review's warnings at write time (a
    blocked document is never stored); ``render_status`` and
    ``render_diagnostics`` are the last result the pane posted for it.
    """

    __tablename__ = "chat_report_revisions"
    __table_args__ = (
        UniqueConstraint("report_id", "revision", name="uq_chat_report_revision"),
        CheckConstraint("revision > 0", name="ck_report_revision_positive"),
        CheckConstraint(
            "bytes BETWEEN 0 AND 1000000 AND bytes = length(CAST(content AS BLOB))",
            name="ck_report_content_bytes",
        ),
        CheckConstraint(
            "title IS NULL OR length(title) <= 200", name="ck_report_title"
        ),
        CheckConstraint(
            "render_status IN ('pending', 'ok', 'warnings', 'errors', 'blocked', 'not_rendered')",
            name="ck_report_render_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[int] = mapped_column(
        ForeignKey("chat_reports.id", ondelete="CASCADE"), nullable=False
    )
    revision: Mapped[int] = mapped_column(nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    bytes: Mapped[int] = mapped_column(nullable=False)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    turn_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_turns.id", ondelete="SET NULL"), nullable=True
    )
    review_findings: Mapped[list[dict[str, object]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    # pending | ok | warnings | errors | blocked | not_rendered
    render_status: Mapped[str] = mapped_column(
        Text, nullable=False, default="pending", server_default="pending"
    )
    render_diagnostics: Mapped[list[dict[str, object]] | None] = mapped_column(
        JSON, nullable=True
    )
    rendered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class GridLayout(Base):
    """One grid's saved column layout (#0437): presentation only, per file.

    Keyed by an allowlisted grid id (:data:`app.grid_layouts.GRID_IDS`);
    ``layout`` is the document :func:`app.grid_layouts.normalize_layout`
    produced, so every row holds a validated, bounded layout. A grid with no
    row uses its defaults. Outside the curated reporting views, so the SQL
    authorizer refuses it like any other base table (#0304).
    """

    __tablename__ = "grid_layouts"

    grid_id: Mapped[str] = mapped_column(Text, primary_key=True)
    layout: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        onupdate=_utcnow,
        nullable=False,
    )
