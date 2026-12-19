"""SQLAlchemy async repository — the only layer that touches the database.

Methods take a session and issue query / mutation calls. No business logic
lives here; the service layer composes these with the pure derivations.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    JSON,
    and_,
    column,
    delete,
    exists,
    func,
    insert,
    literal_column,
    null,
    or_,
    select,
    table,
    text,
    tuple_,
    update,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

import app.matching as matching
from app import grid_layouts
from app.memory import memory_match_expression
from app.models import (
    LABEL_PALETTE,
    MEMORY_FTS_TABLE,
    Account,
    AccountIdentifier,
    AccountKind,
    ApplicationSettings,
    ChatMessage,
    ChatReport,
    ChatReportRevision,
    ChatRole,
    ChatSession,
    ChatToolCall,
    ChatTurn,
    ChatTurnStatus,
    ChatUpload,
    EntryKind,
    EntrySource,
    GridLayout,
    HelocSnapshot,
    Import,
    ImportBatch,
    Label,
    LedgerEntry,
    LedgerEntryLink,
    LedgerImportOverride,
    LedgerOccurrenceLink,
    LinkSource,
    LinkStatus,
    McpAccess,
    Memory,
    MoneyImportRecord,
    OccurrenceStatus,
    Payee,
    RecurringItem,
    RecurringKind,
    RecurringOccurrence,
    RecurringOccurrenceOverride,
    Transfer,
)
from app.models import _utcnow as models_utcnow
from app.ofx import OfxTxn

# Reserved search value used by the UI for entries with no tags.
NO_LABEL_FILTER = "__no_label__"


@dataclass(frozen=True)
class LedgerPage:
    """A bounded, contiguous window of ledger rows, ascending order.

    ``balance_before`` is the running sum (including the account's opening
    balance) strictly before the window's first row — correct for any requested
    window, so a client can drop out-of-window rows without corrupting the
    running balances of the rows it keeps. ``has_older``/``has_newer`` report
    whether rows exist beyond the older/newer edge of the window.
    """

    entries: list[LedgerEntry]
    balance_before: Decimal
    has_older: bool
    has_newer: bool


@dataclass(frozen=True)
class LedgerSearch:
    """One bounded page of ledger search matches, ascending ``(date, id)`` order.

    ``total_matches`` / ``total_sum`` (sum of matched signed amounts) are
    computed over the *entire* filtered result set, independent of pagination,
    so the client can render "N matches · $sum" alongside a single page.
    ``has_older``/``has_newer`` behave exactly like ``LedgerPage``: no cursor
    returns the newest ``limit`` matches, and ``before`` pages toward older
    matches.
    """

    entries: list[LedgerEntry]
    total_matches: int
    total_sum: Decimal
    has_older: bool
    has_newer: bool


def _ledger_artifact_statement(
    *,
    account_ids: list[int],
    start: date | None,
    end: date | None,
    label_ids: list[int] | None,
) -> Any:
    """Build the shared objective scope used by summary and streamed rows."""
    filters: list[Any] = [LedgerEntry.account_id.in_(account_ids)]
    if start is not None:
        filters.append(LedgerEntry.date >= start)
    if end is not None:
        filters.append(LedgerEntry.date <= end)
    if label_ids:
        filters.append(LedgerEntry.label_id.in_(label_ids))
    return (
        select(LedgerEntry)
        .where(and_(*filters))
        .order_by(LedgerEntry.account_id, LedgerEntry.date, LedgerEntry.id)
    )


async def ledger_artifact_summary(
    session: AsyncSession,
    *,
    account_ids: list[int],
    start: date | None,
    end: date | None,
    label_ids: list[int] | None,
) -> tuple[int, Decimal]:
    """Return exact row count and signed sum for one artifact snapshot scope."""
    scoped = (
        _ledger_artifact_statement(
            account_ids=account_ids,
            start=start,
            end=end,
            label_ids=label_ids,
        )
        .order_by(None)
        .subquery()
    )
    row = (
        await session.execute(
            select(
                func.count(), func.coalesce(func.sum(scoped.c.amount), 0)
            ).select_from(scoped)
        )
    ).one()
    return int(row[0]), Decimal(row[1])


async def ledger_artifact_entry_batches(
    session: AsyncSession,
    *,
    account_ids: list[int],
    start: date | None,
    end: date | None,
    label_ids: list[int] | None,
    batch_size: int = 200,
) -> AsyncIterator[list[LedgerEntry]]:
    """Stream deterministic entry batches inside the caller's DB snapshot."""
    statement = _ledger_artifact_statement(
        account_ids=account_ids,
        start=start,
        end=end,
        label_ids=label_ids,
    )
    cursor: tuple[int, date, int] | None = None
    while True:
        page = statement
        if cursor is not None:
            page = page.where(
                tuple_(LedgerEntry.account_id, LedgerEntry.date, LedgerEntry.id)
                > cursor
            )
        entries = list((await session.execute(page.limit(batch_size))).scalars())
        if not entries:
            return
        yield entries
        if len(entries) < batch_size:
            return
        last = entries[-1]
        cursor = (last.account_id, last.date, last.id)


async def ledger_balance_before(
    session: AsyncSession, account_id: int, before: tuple[date, int]
) -> Decimal:
    """Authoritative balance strictly before one ``(date, id)`` cursor."""
    before_date, before_id = before
    amount = await session.scalar(
        select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(
            LedgerEntry.account_id == account_id,
            or_(
                LedgerEntry.date < before_date,
                (LedgerEntry.date == before_date) & (LedgerEntry.id < before_id),
            ),
        )
    )
    return await get_opening_balance(session, account_id) + Decimal(amount or 0)


# ---- accounts ---------------------------------------------------------------


async def list_accounts(session: AsyncSession) -> list[Account]:
    result = await session.execute(select(Account).order_by(Account.kind, Account.name))
    return list(result.scalars().all())


async def ledger_date_coverage(
    session: AsyncSession,
) -> tuple[date | None, date | None]:
    """Return the structural date span covered by ledger transactions."""
    result = await session.execute(
        select(func.min(LedgerEntry.date), func.max(LedgerEntry.date))
    )
    oldest, newest = result.one()
    return oldest, newest


async def get_account(session: AsyncSession, account_id: int) -> Account | None:
    return await session.get(Account, account_id)


async def get_account_named(session: AsyncSession, name: str) -> Account | None:
    """An account by exact name, matched case-insensitively.

    Used by the Money import's automatic account mapping: a Money account
    reuses the existing app account of the same name when one exists.
    """
    result = await session.execute(
        select(Account).where(func.lower(Account.name) == name.lower())
    )
    return result.scalar_one_or_none()


async def list_bank_accounts(session: AsyncSession) -> list[Account]:
    """The bank accounts in a forecast's scope — checking and savings only.

    Credit cards are deliberately excluded (the Cash Flow Forecast draws one
    line per *bank* account; toggling and the aggregate cover just these).
    """
    result = await session.execute(
        select(Account)
        .where(Account.kind.in_([AccountKind.CHECKING, AccountKind.SAVINGS]))
        .order_by(Account.kind, Account.name)
    )
    return list(result.scalars().all())


async def list_credit_accounts(session: AsyncSession) -> list[Account]:
    """The credit-card accounts in a forecast's scope (kind = credit).

    They are surfaced as ``kind="credit"`` account series in the projection: a
    configured card (statement-cycle fields + statement balance) contributes a
    two-payoff cash-flow line, an unconfigured one stays flat at its current-day
    balance.
    """
    result = await session.execute(
        select(Account).where(Account.kind == AccountKind.CREDIT).order_by(Account.name)
    )
    return list(result.scalars().all())


async def create_account(
    session: AsyncSession,
    *,
    name: str,
    kind: str,
    institution_name: str | None,
    opening_balance: Decimal | None = None,
    statement_close_day: int | None = None,
    payment_due_day: int | None = None,
    credit_limit: Decimal | None = None,
    interest_rate: Decimal | None = None,
) -> Account:
    account = Account(
        name=name,
        kind=kind,
        institution_name=institution_name,
        opening_balance=Decimal("0") if opening_balance is None else opening_balance,
        statement_close_day=statement_close_day,
        payment_due_day=payment_due_day,
        credit_limit=credit_limit,
        interest_rate=interest_rate,
    )
    session.add(account)
    await session.flush()
    return account


async def update_account(
    session: AsyncSession, account: Account, updates: dict[str, object]
) -> Account:
    """Apply field updates to an account (open, editable opening balance)."""
    if updates.get("name") is not None:
        account.name = str(updates["name"])
    if "institution_name" in updates:
        value = updates["institution_name"]
        account.institution_name = None if value is None else str(value)
    if updates.get("opening_balance") is not None:
        account.opening_balance = updates["opening_balance"]  # type: ignore[assignment]
    if "statement_close_day" in updates:
        account.statement_close_day = updates["statement_close_day"]  # type: ignore[assignment]
    if "payment_due_day" in updates:
        account.payment_due_day = updates["payment_due_day"]  # type: ignore[assignment]
    # HELOC terms are explicitly clearable: a key present with ``None`` unsets
    # the stored limit/rate rather than being ignored as "not supplied".
    if "credit_limit" in updates:
        account.credit_limit = updates["credit_limit"]  # type: ignore[assignment]
    if "interest_rate" in updates:
        account.interest_rate = updates["interest_rate"]  # type: ignore[assignment]
    await session.flush()
    return account


# ---- HELOC lender snapshots (feature #0175) ---------------------------------


async def create_heloc_snapshot(
    session: AsyncSession,
    *,
    account_id: int,
    as_of: date,
    amount_due: Decimal | None,
    next_due_date: date | None,
    payoff_amount: Decimal | None,
    payoff_through_date: date | None,
    interest_ytd: Decimal | None,
    interest_prior_year: Decimal | None,
    late_fees: Decimal | None,
) -> HelocSnapshot:
    """Append a dated lender snapshot; never rewrites an earlier one."""
    snapshot = HelocSnapshot(
        account_id=account_id,
        as_of=as_of,
        amount_due=amount_due,
        next_due_date=next_due_date,
        payoff_amount=payoff_amount,
        payoff_through_date=payoff_through_date,
        interest_ytd=interest_ytd,
        interest_prior_year=interest_prior_year,
        late_fees=late_fees,
    )
    session.add(snapshot)
    await session.flush()
    return snapshot


async def latest_heloc_snapshot(
    session: AsyncSession, account_id: int
) -> HelocSnapshot | None:
    """The most recent snapshot by ``(as_of, id)``, or ``None`` when there is
    no lender report at all. History is preserved, never overwritten."""
    result = await session.execute(
        select(HelocSnapshot)
        .where(HelocSnapshot.account_id == account_id)
        .order_by(HelocSnapshot.as_of.desc(), HelocSnapshot.id.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def list_heloc_snapshots(
    session: AsyncSession, account_id: int
) -> list[HelocSnapshot]:
    """Every snapshot for an account, newest first."""
    result = await session.execute(
        select(HelocSnapshot)
        .where(HelocSnapshot.account_id == account_id)
        .order_by(HelocSnapshot.as_of.desc(), HelocSnapshot.id.desc())
    )
    return list(result.scalars().all())


async def delete_account(session: AsyncSession, account_id: int) -> bool:
    account = await session.get(Account, account_id)
    if account is None:
        return False
    await session.delete(account)
    await session.flush()
    return True


async def get_opening_balance(session: AsyncSession, account_id: int) -> Decimal:
    """The account's client-side opening balance (0 when unset/absent)."""
    result = await session.execute(
        select(Account.opening_balance).where(Account.id == account_id)
    )
    value = result.scalar_one_or_none()
    return Decimal(value) if value is not None else Decimal("0")


async def account_balance(
    session: AsyncSession, account_id: int, asof: date | None = None
) -> Decimal:
    """The account's balance: opening balance plus the ledger sum.

    When ``asof`` is given, only entries dated **on or before** that date count
    (the forecast anchor must not pre-sum future-dated entries — issue #0036);
    when omitted, every entry in the account counts (the whole-account balance
    used by the accounts list).
    """
    opening = await get_opening_balance(session, account_id)
    stmt = select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(
        LedgerEntry.account_id == account_id
    )
    if asof is not None:
        stmt = stmt.where(LedgerEntry.date <= asof)
    result = await session.execute(stmt)
    value = result.scalar_one()
    return opening + Decimal(value)


async def sum_credits_after(
    session: AsyncSession,
    account_id: int,
    after: date,
    through: date | None = None,
) -> Decimal:
    """The sum of positive (credit/payment) ledger amounts dated after ``after``,
    optionally bounded at ``through`` (inclusive).

    Used to reconcile a credit card's two-payoff. ``paid_since_close`` is the
    total of payment credits **posted** after the last statement close, which the
    bank has already applied against the current statement (net-credits
    reconciliation) — the caller passes ``through=today`` so a future-dated
    payment the user has merely *scheduled* is not counted as already paid
    (issue #0163). The same call with ``after=today`` and no bound returns those
    scheduled payments instead.
    """
    stmt = select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(
        LedgerEntry.account_id == account_id,
        LedgerEntry.date > after,
        LedgerEntry.amount > 0,
    )
    if through is not None:
        stmt = stmt.where(LedgerEntry.date <= through)
    result = await session.execute(stmt)
    return Decimal(result.scalar_one())


async def balance_through(
    session: AsyncSession,
    account_id: int,
    entry_date: date,
    entry_id: int,
) -> Decimal:
    """The running sum of entries up to and including ``(entry_date, entry_id)``.

    Used to report a single created/edited row's correct running balance (AC.5):
    it equals the cumulative sum in ``(date, id)`` order through that row, plus
    the account's opening balance, not the whole-account total.
    """
    opening = await get_opening_balance(session, account_id)
    sum_result = await session.execute(
        select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(
            LedgerEntry.account_id == account_id,
            or_(
                LedgerEntry.date < entry_date,
                (LedgerEntry.date == entry_date) & (LedgerEntry.id <= entry_id),
            ),
        )
    )
    return opening + Decimal(sum_result.scalar_one())


# ---- identifiers ------------------------------------------------------------


async def list_identifiers(
    session: AsyncSession, account_id: int
) -> list[AccountIdentifier]:
    result = await session.execute(
        select(AccountIdentifier)
        .where(AccountIdentifier.account_id == account_id)
        .order_by(AccountIdentifier.id)
    )
    return list(result.scalars().all())


async def get_identifier(
    session: AsyncSession,
    *,
    kind: str,
    routing_number: str | None,
    account_number: str,
) -> AccountIdentifier | None:
    result = await session.execute(
        select(AccountIdentifier).where(
            AccountIdentifier.kind == kind,
            AccountIdentifier.routing_number == routing_number,
            AccountIdentifier.account_number == account_number,
        )
    )
    return result.scalar_one_or_none()


async def create_identifier(
    session: AsyncSession,
    *,
    account_id: int,
    kind: str,
    routing_number: str | None,
    account_number: str,
    institution_id: str | None,
) -> AccountIdentifier:
    identifier = AccountIdentifier(
        account_id=account_id,
        kind=kind,
        routing_number=routing_number,
        account_number=account_number,
        institution_id=institution_id,
    )
    session.add(identifier)
    await session.flush()
    return identifier


# ---- ledger -----------------------------------------------------------------


async def get_existing_fitids(session: AsyncSession, account_id: int) -> set[str]:
    result = await session.execute(
        select(LedgerEntry.fitid).where(
            LedgerEntry.account_id == account_id,
            LedgerEntry.fitid.is_not(None),
        )
    )
    return {fitid for (fitid,) in result.all() if fitid is not None}


async def list_existing_content_keys(
    session: AsyncSession, account_id: int
) -> list[tuple[date, Decimal]]:
    """Every ``(date, signed-amount)`` the account already holds **from an
    import** (issue #0035).

    The cross-source dedup key for import planning: a Money-imported row and the
    matching bank QFX row are the same real transaction but carry different
    ``fitid``s, so the only shared identity is the ``(date, amount)`` pair.
    **Manual-source rows are excluded** from the held set: a QFX row that
    coincides with a manually-entered entry is a genuinely new import (the user
    should be offered a match to it, not have it silently swallowed), so it must
    not count as an already-held duplicate. The count of repetitions is
    significant (two identical transfers on one day), so this returns one entry
    per ledger row.
    """
    result = await session.execute(
        select(LedgerEntry.date, LedgerEntry.amount).where(
            LedgerEntry.account_id == account_id,
            LedgerEntry.source != EntrySource.MANUAL.value,
        )
    )
    return [(d, a) for d, a in result.all()]


async def list_future_ledger_entries(
    session: AsyncSession, account_id: int, after: date
) -> list[LedgerEntry]:
    """The account's ledger entries dated strictly after ``after`` (issue #0036).

    These are already-entered register transactions (manual or imported) dated in
    the future; the forecast projects each as a discrete transaction on its date
    rather than pre-summing them into today's anchor balance.
    """
    result = await session.execute(
        select(LedgerEntry)
        .where(LedgerEntry.account_id == account_id, LedgerEntry.date > after)
        .order_by(LedgerEntry.date, LedgerEntry.id)
    )
    return list(result.scalars().all())


async def insert_entries(
    session: AsyncSession, account_id: int, import_id: int, txns: list[OfxTxn]
) -> list[LedgerEntry]:
    entries = [
        LedgerEntry(
            account_id=account_id,
            date=txn.date,
            amount=txn.amount,
            payee=txn.name,
            memo=txn.memo,
            check_num=txn.check_num,
            source=EntrySource.IMPORTED,
            fitid=txn.fitid,
            import_id=import_id,
        )
        for txn in txns
    ]
    session.add_all(entries)
    await session.flush()
    return entries


async def insert_money_entries(
    session: AsyncSession,
    account_id: int,
    import_id: int,
    rows: list[tuple[str, date, Decimal, str, str | None, str | None]],
) -> list[LedgerEntry]:
    """Insert Money-imported postings as ``money_imported`` ledger rows
    (issues #0013, #0015).

    Each ``row`` is ``(fitid, date, amount, payee, memo, check_num)`` in that
    order. ``amount`` is a signed :class:`decimal.Decimal` (bill negative,
    deposit positive). Money postings carry their own distinct source
    (``money_imported``) so they are never auto-matched and are displayed with a
    Money-specific label/icon — unlike OFX/QFX rows (``imported``, issue #0015).
    Idempotency is the caller's job (skip rows whose fitid already exists); the
    partial-unique ``(account_id, fitid)`` index is the DB-level backstop, so a
    re-import can never duplicate a posting.
    """
    entries = [
        LedgerEntry(
            account_id=account_id,
            date=row[1],
            amount=row[2],
            payee=row[3],
            memo=row[4],
            check_num=row[5],
            source=EntrySource.MONEY_IMPORTED,
            fitid=row[0],
            import_id=import_id,
        )
        for row in rows
    ]
    session.add_all(entries)
    await session.flush()
    return entries


async def create_import(
    session: AsyncSession,
    *,
    account_id: int,
    batch_id: int,
    identifier_id: int | None,
    inserted_count: int,
    skipped_count: int,
    sha256: str | None = None,
    first_date: date | None = None,
    last_date: date | None = None,
) -> Import:
    record = Import(
        account_id=account_id,
        batch_id=batch_id,
        identifier_id=identifier_id,
        inserted_count=inserted_count,
        skipped_count=skipped_count,
        sha256=sha256,
        first_date=first_date,
        last_date=last_date,
    )
    session.add(record)
    await session.flush()
    return record


async def find_repeat_import(
    session: AsyncSession,
    *,
    sha256: str,
    account_id: int | None,
    first_date: date | None,
    last_date: date | None,
) -> tuple[Import, str, str] | None:
    """An earlier import of the same file, or of the same account and dates.

    Returns the import, its account's name, and ``"file"`` or ``"dates"``.
    """
    from app.models import Account

    result = await session.execute(
        select(Import, Account.name)
        .join(Account, Account.id == Import.account_id)
        .where(Import.sha256 == sha256)
        .order_by(Import.imported_at.desc())
        .limit(1)
    )
    row = result.first()
    if row is not None:
        return row[0], row[1], "file"
    if account_id is None or first_date is None or last_date is None:
        return None
    result = await session.execute(
        select(Import, Account.name)
        .join(Account, Account.id == Import.account_id)
        .where(
            Import.account_id == account_id,
            Import.first_date == first_date,
            Import.last_date == last_date,
        )
        .order_by(Import.imported_at.desc())
        .limit(1)
    )
    row = result.first()
    return (row[0], row[1], "dates") if row is not None else None


async def create_import_batch(session: AsyncSession, *, source: str) -> ImportBatch:
    """Create the shared provenance boundary for one completed import action."""
    record = ImportBatch(source=source)
    session.add(record)
    await session.flush()
    return record


async def ledger_page(
    session: AsyncSession,
    account_id: int,
    limit: int,
    *,
    after: tuple[date, int] | None = None,
    before: tuple[date, int] | None = None,
) -> LedgerPage:
    """Fetch one bounded window of ledger rows in ascending ``(date, id)`` order.

    ``after`` returns the ``limit`` newest rows strictly newer than the cursor;
    ``before`` returns the ``limit`` newest rows strictly older than the cursor;
    neither returns the most recent ``limit`` rows (the "tail"). ``after`` and
    ``before`` are mutually exclusive. ``balance_before`` is always the running
    sum (including the account opening balance) strictly before the window's
    first row, correct for any requested window.
    """
    if before is not None and after is not None:
        raise ValueError("before and after cursors are mutually exclusive")

    if after is not None:
        after_date, after_id = after
        stmt = (
            select(LedgerEntry)
            .where(
                LedgerEntry.account_id == account_id,
                or_(
                    LedgerEntry.date > after_date,
                    (LedgerEntry.date == after_date) & (LedgerEntry.id > after_id),
                ),
            )
            .order_by(LedgerEntry.date, LedgerEntry.id)
            .limit(limit + 1)
        )
        rows = list((await session.execute(stmt)).scalars().all())
        has_older = True
        has_newer = len(rows) > limit
        page = rows[:limit]
    elif before is not None:
        before_date, before_id = before
        stmt = (
            select(LedgerEntry)
            .where(
                LedgerEntry.account_id == account_id,
                or_(
                    LedgerEntry.date < before_date,
                    (LedgerEntry.date == before_date) & (LedgerEntry.id < before_id),
                ),
            )
            .order_by(LedgerEntry.date.desc(), LedgerEntry.id.desc())
            .limit(limit + 1)
        )
        rows = list((await session.execute(stmt)).scalars().all())
        has_older = len(rows) > limit
        has_newer = True
        page = list(reversed(rows[:limit]))
    else:
        stmt = (
            select(LedgerEntry)
            .where(LedgerEntry.account_id == account_id)
            .order_by(LedgerEntry.date.desc(), LedgerEntry.id.desc())
            .limit(limit + 1)
        )
        rows = list((await session.execute(stmt)).scalars().all())
        has_older = len(rows) > limit
        has_newer = False
        page = list(reversed(rows[:limit]))

    opening = await get_opening_balance(session, account_id)
    balance_before = opening
    if page:
        first = page[0]
        sum_result = await session.execute(
            select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(
                LedgerEntry.account_id == account_id,
                or_(
                    LedgerEntry.date < first.date,
                    (LedgerEntry.date == first.date) & (LedgerEntry.id < first.id),
                ),
            )
        )
        balance_before = opening + Decimal(sum_result.scalar_one())

    return LedgerPage(
        entries=page,
        balance_before=balance_before,
        has_older=has_older,
        has_newer=has_newer,
    )


def _like_escape(value: str) -> str:
    """Escape ``%``/``_`` (and ``\\``) so a user-supplied term matches literally.

    ``ILIKE '%…%'`` is a substring match over ``payee``/``memo``; without
    escaping, a user searching for ``50%`` or ``a_b`` would treat the wildcards
    as pattern syntax. Postgres treats ``\\`` as the default LIKE escape, so we
    escape backslash first, then the two wildcards.
    """
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def search_ledger(
    session: AsyncSession,
    *,
    q: str | None,
    account_ids: list[int] | None,
    date_from: date | None,
    date_to: date | None,
    amount_min: Decimal | None,
    amount_max: Decimal | None,
    kind: EntryKind | None,
    label: str | None,
    limit: int,
    before: tuple[date, int] | None,
    label_scope: int | str | None = None,
    budget_direction: str | None = None,
) -> LedgerSearch:
    """Search ledger rows across one account (``account_ids``) or all.

    Free-text ``q`` is matched case-insensitively as a substring against
    ``payee`` and ``memo``; the structured filters narrow by owning account,
    date range, signed-amount range, ``kind``, and an exact label name
    (case-insensitive), or the reserved :data:`NO_LABEL_FILTER` value for
    unlabelled entries. Ordering and pagination mirror :func:`ledger_page`
    (ascending ``(date, id)``; no cursor returns the newest ``limit`` matches,
    ``before`` pages toward older matches) so results stay bounded on a large
    ledger. ``total_matches``/``total_sum`` are computed over the whole
    filtered set, independent of pagination.
    """

    def _filters() -> list[Any]:
        conds: list[Any] = []
        if account_ids is not None:
            if len(account_ids) == 1:
                conds.append(LedgerEntry.account_id == account_ids[0])
            elif account_ids:
                conds.append(LedgerEntry.account_id.in_(account_ids))
        if q:
            pattern = f"%{_like_escape(q)}%"
            conds.append(
                or_(
                    LedgerEntry.payee.ilike(pattern),
                    LedgerEntry.memo.ilike(pattern),
                )
            )
        if date_from is not None:
            conds.append(LedgerEntry.date >= date_from)
        if date_to is not None:
            conds.append(LedgerEntry.date <= date_to)
        if amount_min is not None:
            conds.append(LedgerEntry.amount >= amount_min)
        if amount_max is not None:
            conds.append(LedgerEntry.amount <= amount_max)
        if kind is not None:
            conds.append(LedgerEntry.kind == kind)
        if label == NO_LABEL_FILTER:
            conds.append(LedgerEntry.label_id.is_(None))
        elif label:
            conds.append(
                LedgerEntry.label_id.in_(
                    select(Label.id).where(
                        Label.name.ilike(_like_escape(label), escape="\\")
                    )
                )
            )
        if label_scope == "unlabelled":
            conds.append(LedgerEntry.label_id.is_(None))
        elif label_scope is not None:
            conds.append(LedgerEntry.label_id == label_scope)
        if budget_direction is not None:
            conds.extend(_budget_eligible())
            conds.append(
                LedgerEntry.amount < 0
                if budget_direction == "outflow"
                else LedgerEntry.amount > 0
            )
        return conds

    def _base() -> Any:
        return select(LedgerEntry).where(*_filters())

    filters = _filters()
    if before is not None:
        before_date, before_id = before
        stmt = (
            _base()
            .where(
                or_(
                    LedgerEntry.date < before_date,
                    (LedgerEntry.date == before_date) & (LedgerEntry.id < before_id),
                )
            )
            .order_by(LedgerEntry.date.desc(), LedgerEntry.id.desc())
            .limit(limit + 1)
        )
        rows = list((await session.execute(stmt)).scalars().all())
        has_older = len(rows) > limit
        has_newer = True
        page = list(reversed(rows[:limit]))
    else:
        stmt = (
            _base()
            .order_by(LedgerEntry.date.desc(), LedgerEntry.id.desc())
            .limit(limit + 1)
        )
        rows = list((await session.execute(stmt)).scalars().all())
        has_older = len(rows) > limit
        has_newer = False
        page = list(reversed(rows[:limit]))

    count_stmt = select(func.count()).select_from(LedgerEntry).where(*filters)
    count_result = await session.execute(count_stmt)
    total_matches = int(count_result.scalar_one())

    sum_stmt = select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(*filters)
    sum_result = await session.execute(sum_stmt)
    total_sum = Decimal(sum_result.scalar_one())

    return LedgerSearch(
        entries=page,
        total_matches=total_matches,
        total_sum=total_sum,
        has_older=has_older,
        has_newer=has_newer,
    )


async def count_ledger_entries(session: AsyncSession, account_id: int) -> int:
    """How many ledger rows an account has (empty == awaiting first import)."""
    result = await session.execute(
        select(func.count())
        .select_from(LedgerEntry)
        .where(LedgerEntry.account_id == account_id)
    )
    return int(result.scalar_one())


async def search_ledger_ids(
    session: AsyncSession,
    *,
    q: str | None,
    account_ids: list[int] | None,
    date_from: date | None,
    date_to: date | None,
    amount_min: Decimal | None,
    amount_max: Decimal | None,
    kind: EntryKind | None,
    label: str | None,
    label_scope: int | str | None = None,
    budget_direction: str | None = None,
) -> list[int]:
    """Return every id in a search, paging internally without a result cap."""
    ids: list[int] = []
    before: tuple[date, int] | None = None
    while True:
        result = await search_ledger(
            session,
            q=q,
            account_ids=account_ids,
            date_from=date_from,
            date_to=date_to,
            amount_min=amount_min,
            amount_max=amount_max,
            kind=kind,
            label=label,
            limit=200,
            before=before,
            label_scope=label_scope,
            budget_direction=budget_direction,
        )
        ids.extend(entry.id for entry in result.entries)
        if not result.has_older or not result.entries:
            return ids
        oldest = result.entries[0]
        before = (oldest.date, oldest.id)


async def list_spending_transactions(
    session: AsyncSession,
    *,
    date_from: date | None,
    date_to: date | None,
) -> list[tuple[LedgerEntry, int | None]]:
    """Return every spending ledger entry and its label in the date range.

    There is intentionally no pagination here: reports must cover the complete
    range, not a visible ledger window. The service/API performs aggregation.
    An unlabelled entry comes back with a ``None`` label id, which the
    derivation aggregates as the report's uncategorized remainder (#0194).
    """
    stmt = select(LedgerEntry, LedgerEntry.label_id).where(
        LedgerEntry.amount < 0, LedgerEntry.kind != EntryKind.TRANSFER
    )
    if date_from is not None:
        stmt = stmt.where(LedgerEntry.date >= date_from)
    if date_to is not None:
        stmt = stmt.where(LedgerEntry.date <= date_to)
    result = await session.execute(stmt)
    return [(entry, label_id) for entry, label_id in result.all()]


async def create_ledger_entry(
    session: AsyncSession,
    *,
    account_id: int,
    entry_date: date,
    amount: Decimal,
    payee: str,
    memo: str | None,
    check_num: str | None,
    kind: EntryKind = EntryKind.MANUAL,
) -> LedgerEntry:
    entry = LedgerEntry(
        account_id=account_id,
        date=entry_date,
        amount=amount,
        payee=payee,
        memo=memo,
        check_num=check_num,
        kind=kind,
        source=EntrySource.MANUAL,
    )
    session.add(entry)
    await session.flush()
    return entry


async def get_ledger_entry(session: AsyncSession, entry_id: int) -> LedgerEntry | None:
    return await session.get(LedgerEntry, entry_id)


async def delete_ledger_entry(session: AsyncSession, entry: LedgerEntry) -> None:
    await session.delete(entry)


async def create_transfer(
    session: AsyncSession, *, from_entry_id: int, to_entry_id: int
) -> Transfer:
    transfer = Transfer(from_entry_id=from_entry_id, to_entry_id=to_entry_id)
    session.add(transfer)
    await session.flush()
    return transfer


async def get_transfer_for_entry(
    session: AsyncSession, entry_id: int
) -> Transfer | None:
    """The transfer a ledger row is a leg of, if it is one (either side)."""
    stmt = select(Transfer).where(
        or_(Transfer.from_entry_id == entry_id, Transfer.to_entry_id == entry_id)
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def get_ledger_entries(
    session: AsyncSession, entry_ids: list[int]
) -> dict[int, LedgerEntry]:
    """Fetch many ledger rows by id in ONE query (feature #0069 batching)."""
    if not entry_ids:
        return {}
    result = await session.execute(
        select(LedgerEntry).where(LedgerEntry.id.in_(entry_ids))
    )
    return {e.id: e for e in result.scalars().all()}


async def get_transfers_for_entries(
    session: AsyncSession, entry_ids: list[int]
) -> dict[int, list[Transfer]]:
    """Transfers whose From/To leg is any of ``entry_ids``, in ONE query."""
    if not entry_ids:
        return {}
    result = await session.execute(
        select(Transfer).where(
            or_(
                Transfer.from_entry_id.in_(entry_ids),
                Transfer.to_entry_id.in_(entry_ids),
            )
        )
    )
    out: dict[int, list[Transfer]] = {}
    for transfer in result.scalars().all():
        out.setdefault(transfer.from_entry_id, []).append(transfer)
        out.setdefault(transfer.to_entry_id, []).append(transfer)
    return out


async def get_current_reconciliations(
    session: AsyncSession, entry_ids: list[int]
) -> dict[
    int, tuple[LedgerOccurrenceLink, RecurringOccurrence, RecurringItem, Payee | None]
]:
    """Active reconciliation contexts for many entries in ONE query (batching).

    Mirrors :func:`get_current_reconciliation` per entry: the accepted link wins
    over the most recent proposed link; rejected links are ignored. Returns
    ``{entry_id: (link, occurrence, item, payee)}``.
    """
    if not entry_ids:
        return {}
    rows = (
        await session.execute(
            select(LedgerOccurrenceLink, RecurringOccurrence, RecurringItem, Payee)
            .join(
                RecurringOccurrence,
                RecurringOccurrence.id == LedgerOccurrenceLink.occurrence_id,
            )
            .join(RecurringItem, RecurringItem.id == RecurringOccurrence.item_id)
            .outerjoin(Payee, Payee.id == RecurringItem.payee_id)
            .where(
                LedgerOccurrenceLink.ledger_entry_id.in_(entry_ids),
                LedgerOccurrenceLink.status.in_(
                    [LinkStatus.ACCEPTED.value, LinkStatus.PROPOSED.value]
                ),
            )
            .order_by(LedgerOccurrenceLink.id.desc())
        )
    ).all()
    accepted: dict[int, Any] = {}
    proposed: dict[int, Any] = {}
    for row in rows:
        link: LedgerOccurrenceLink = row[0]
        if link.status == LinkStatus.ACCEPTED:
            accepted.setdefault(link.ledger_entry_id, row)
        else:
            proposed.setdefault(link.ledger_entry_id, row)
    out: dict[int, Any] = {}
    for entry_id in entry_ids:
        if entry_id in accepted:
            out[entry_id] = accepted[entry_id]
        elif entry_id in proposed:
            out[entry_id] = proposed[entry_id]
    return out


async def get_manual_matches(
    session: AsyncSession, entry_ids: list[int]
) -> dict[int, tuple[LedgerEntryLink, LedgerEntry | None]]:
    """Manual-entry match links for many imported entries in ONE query + 1.

    Mirrors :func:`get_manual_match` per entry: an accepted link wins over the
    most recent proposed link (a proposed link still references the manual row,
    which is fetched in a single batched query; an accepted match has none).
    Returns ``{imported_entry_id: (link, manual_or_None)}``.
    """
    if not entry_ids:
        return {}
    links = (
        (
            await session.execute(
                select(LedgerEntryLink)
                .where(
                    LedgerEntryLink.imported_entry_id.in_(entry_ids),
                    LedgerEntryLink.status.in_(
                        [LinkStatus.ACCEPTED.value, LinkStatus.PROPOSED.value]
                    ),
                )
                .order_by(LedgerEntryLink.id.desc())
            )
        )
        .scalars()
        .all()
    )
    accepted: dict[int, LedgerEntryLink] = {}
    proposed: dict[int, LedgerEntryLink] = {}
    for link in links:
        if link.status == LinkStatus.ACCEPTED:
            accepted.setdefault(link.imported_entry_id, link)
        else:
            proposed.setdefault(link.imported_entry_id, link)
    manual_ids = [
        link.manual_entry_id
        for link in list(accepted.values()) + list(proposed.values())
        if link.manual_entry_id is not None
    ]
    manual_by_id = await get_ledger_entries(session, manual_ids)
    out: dict[int, tuple[LedgerEntryLink, LedgerEntry | None]] = {}
    for entry_id in entry_ids:
        match_link = accepted.get(entry_id) or proposed.get(entry_id)
        if match_link is None:
            continue
        manual = (
            manual_by_id.get(match_link.manual_entry_id)
            if match_link.manual_entry_id
            else None
        )
        out[entry_id] = (match_link, manual)
    return out


# ---- overrides --------------------------------------------------------------


async def get_override(
    session: AsyncSession, entry_id: int
) -> LedgerImportOverride | None:
    result = await session.execute(
        select(LedgerImportOverride).where(
            LedgerImportOverride.ledger_entry_id == entry_id
        )
    )
    return result.scalar_one_or_none()


async def create_override(
    session: AsyncSession,
    *,
    entry: LedgerEntry,
    original_amount: Decimal,
    original_date: date,
    original_payee: str,
    original_memo: str | None,
    original_check_num: str | None,
    original_fitid: str | None,
) -> LedgerImportOverride:
    override = LedgerImportOverride(
        ledger_entry_id=entry.id,
        original_amount=original_amount,
        original_date=original_date,
        original_payee=original_payee,
        original_memo=original_memo,
        original_check_num=original_check_num,
        original_fitid=original_fitid,
    )
    session.add(override)
    await session.flush()
    return override


# ---- payees / labels --------------------------------------------------------


async def list_payees(session: AsyncSession, q: str | None = None) -> list[Payee]:
    """All payees, optionally filtered case-insensitively, ordered by name."""
    stmt = select(Payee).order_by(Payee.name)
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(func.lower(Payee.name).like(like))
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def get_payee(session: AsyncSession, payee_id: int | None) -> Payee | None:
    return await session.get(Payee, payee_id) if payee_id is not None else None


async def get_payee_named(session: AsyncSession, name: str) -> Payee | None:
    result = await session.execute(
        select(Payee).where(func.lower(Payee.name) == name.lower())
    )
    return result.scalar_one_or_none()


async def create_payee(session: AsyncSession, name: str) -> Payee:
    payee = Payee(name=name)
    session.add(payee)
    await session.flush()
    return payee


async def list_labels(session: AsyncSession, q: str | None = None) -> list[Label]:
    """All labels, optionally filtered case-insensitively, ordered by name."""
    stmt = select(Label).order_by(Label.name)
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(func.lower(Label.name).like(like))
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def get_label(session: AsyncSession, label_id: int) -> Label | None:
    return await session.get(Label, label_id)


async def get_labels_many(
    session: AsyncSession, label_ids: Iterable[int | None]
) -> dict[int, Label]:
    """Labels by id in one query; ``None`` and unknown ids are absent."""
    ids = {label_id for label_id in label_ids if label_id is not None}
    if not ids:
        return {}
    result = await session.execute(select(Label).where(Label.id.in_(ids)))
    return {label.id: label for label in result.scalars().all()}


async def get_label_named(session: AsyncSession, name: str) -> Label | None:
    result = await session.execute(
        select(Label).where(func.lower(Label.name) == name.lower())
    )
    return result.scalar_one_or_none()


async def create_label(
    session: AsyncSession, name: str, color: str | None = None
) -> Label:
    label = Label(name=name)
    session.add(label)
    await session.flush()
    # Assign the palette color only after ``flush`` so it can depend on the
    # freshly-assigned ``id``. An explicit color always wins.
    label.color = color or LABEL_PALETTE[label.id % len(LABEL_PALETTE)]
    return label


async def update_label_color(session: AsyncSession, label: Label, color: str) -> Label:
    label.color = color
    await session.flush()
    return label


async def update_label_spending_visibility(
    session: AsyncSession, values: dict[int, bool]
) -> list[Label] | None:
    """Update a reviewed set atomically; return ``None`` for any unknown id."""
    if not values:
        return []
    result = await session.execute(select(Label).where(Label.id.in_(values)))
    labels = list(result.scalars().all())
    if len(labels) != len(values):
        return None
    for label in labels:
        label.spending_visible = values[label.id]
    await session.flush()
    return labels


async def delete_label(session: AsyncSession, label: Label) -> None:
    await session.delete(label)
    await session.flush()


async def count_labels_usage(
    session: AsyncSession, label_ids: list[int]
) -> dict[int, int]:
    """Per-label usage: ledger entries plus recurring series carrying each label.

    Two grouped queries, so ``GET /api/labels`` is not O(n) round-trips.
    """
    usage = dict.fromkeys(label_ids, 0)
    if not label_ids:
        return usage
    statements = [
        select(LedgerEntry.label_id, func.count())
        .where(LedgerEntry.label_id.in_(label_ids))
        .group_by(LedgerEntry.label_id),
        select(RecurringItem.label_id, func.count())
        .where(RecurringItem.label_id.in_(label_ids))
        .group_by(RecurringItem.label_id),
    ]
    for stmt in statements:
        for label_id, count in (await session.execute(stmt)).all():
            usage[label_id] += int(count)
    return usage


async def count_label_usage(session: AsyncSession, label_id: int) -> int:
    """Entries plus series carrying one label; it is undeletable while > 0."""
    return (await count_labels_usage(session, [label_id])).get(label_id, 0)


# ---- recurring --------------------------------------------------------------


async def list_recurring(session: AsyncSession) -> list[RecurringItem]:
    """Active series soonest-due first.

    The reconciliation match picker renders this order directly, where the
    due-now series is the likely match (#0243).
    """
    result = await session.execute(
        select(RecurringItem)
        .where(RecurringItem.active.is_(True))
        .order_by(RecurringItem.next_date.asc(), RecurringItem.id)
    )
    return list(result.scalars().all())


async def list_all_recurring(session: AsyncSession) -> list[RecurringItem]:
    """Every series regardless of active flag (edit/restore paths)."""
    result = await session.execute(select(RecurringItem).order_by(RecurringItem.id))
    return list(result.scalars().all())


async def get_recurring(session: AsyncSession, item_id: int) -> RecurringItem | None:
    return await session.get(RecurringItem, item_id)


async def get_recurring_by_natural_key(
    session: AsyncSession,
    *,
    kind: str,
    payee_id: int,
    account_id: int,
) -> RecurringItem | None:
    """A series matching a Money import's natural key, used for idempotency.

    A re-import of a ``.mny`` should refresh the existing schedule, not create a
    duplicate, so the natural key is exactly what Money defines a series by:
    kind (bill/deposit) + payee + account. Only the **most recent** (highest id)
    active match is returned; inactive/soft-deleted series never block a fresh
    import.
    """
    result = await session.execute(
        select(RecurringItem)
        .where(
            RecurringItem.kind == kind,
            RecurringItem.payee_id == payee_id,
            RecurringItem.account_id == account_id,
            RecurringItem.active.is_(True),
        )
        .order_by(RecurringItem.id.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def create_recurring(
    session: AsyncSession,
    *,
    kind: str,
    payee_id: int | None,
    account_id: int,
    amount: Decimal,
    frequency: str,
    next_date: date,
    remaining_count: int | None,
    memo: str | None,
    budget_only: bool = False,
    to_account_id: int | None = None,
) -> RecurringItem:
    item = RecurringItem(
        kind=RecurringKind(kind),
        budget_only=budget_only,
        to_account_id=to_account_id,
        payee_id=payee_id,
        account_id=account_id,
        amount=amount,
        frequency=frequency,
        next_date=next_date,
        anchor_day=next_date.day,
        remaining_count=remaining_count,
        memo=memo,
    )
    session.add(item)
    await session.flush()
    return item


async def soft_delete_recurring(session: AsyncSession, item: RecurringItem) -> None:
    """Deactivate a series; its history and occurrences are retained."""
    item.active = False
    await session.flush()


async def list_occurrences(
    session: AsyncSession, item_id: int
) -> list[RecurringOccurrence]:
    result = await session.execute(
        select(RecurringOccurrence)
        .where(RecurringOccurrence.item_id == item_id)
        .order_by(RecurringOccurrence.seq)
    )
    return list(result.scalars().all())


async def list_occurrences_entered_from(
    session: AsyncSession, ledger_entry_id: int
) -> list[RecurringOccurrence]:
    """Every occurrence whose ``ledger_entry_id`` points at *ledger_entry_id*.

    A list rather than a single row so the accept path repoints all of them and
    can never leave one behind (#0235); in practice a ledger entry records at
    most one occurrence.
    """
    result = await session.execute(
        select(RecurringOccurrence)
        .where(RecurringOccurrence.ledger_entry_id == ledger_entry_id)
        .order_by(RecurringOccurrence.id)
    )
    return list(result.scalars().all())


async def get_pending_occurrence(
    session: AsyncSession, item_id: int
) -> RecurringOccurrence | None:
    """The earliest pending occurrence (the series' current, unrecorded one)."""
    result = await session.execute(
        select(RecurringOccurrence)
        .where(
            RecurringOccurrence.item_id == item_id,
            RecurringOccurrence.status == "pending",
        )
        .order_by(RecurringOccurrence.seq)
        .limit(1)
    )
    return result.scalar_one_or_none()


async def list_pending_occurrences(
    session: AsyncSession, item_id: int
) -> list[RecurringOccurrence]:
    """Every pending occurrence for a series, in sequence order.

    Normally a series holds a single current occurrence; multiple pile up only
    if a horizon was materialized ahead. The skip logic uses this to decide
    which ones are overdue vs still upcoming.
    """
    result = await session.execute(
        select(RecurringOccurrence)
        .where(
            RecurringOccurrence.item_id == item_id,
            RecurringOccurrence.status == "pending",
        )
        .order_by(RecurringOccurrence.seq)
    )
    return list(result.scalars().all())


async def get_last_posted(session: AsyncSession, item_id: int) -> date | None:
    """The most recent ledger date for a series' entered occurrences.

    ``last_posted`` is "money that moved": an occurrence is only considered
    entered when it is linked to a ledger row (set by the Enter-in-ledger flow,
    Phase 3). Until then there is no posted activity and the grid shows none.
    """
    result = await session.execute(
        select(func.max(LedgerEntry.date))
        .select_from(RecurringOccurrence)
        .join(LedgerEntry, LedgerEntry.id == RecurringOccurrence.ledger_entry_id)
        .where(
            RecurringOccurrence.item_id == item_id,
            RecurringOccurrence.status == "entered",
        )
    )
    return result.scalar_one_or_none()


async def create_occurrence(
    session: AsyncSession,
    *,
    item_id: int,
    seq: int,
    due_date: date,
    scheduled_amount: Decimal | None = None,
    status: str = "pending",
) -> RecurringOccurrence:
    occurrence = RecurringOccurrence(
        item_id=item_id,
        seq=seq,
        due_date=due_date,
        scheduled_amount=scheduled_amount,
        status=OccurrenceStatus(status),
    )
    session.add(occurrence)
    await session.flush()
    return occurrence


# ---- per-occurrence amount overrides (#0318) ---------------------------------


async def list_overrides(
    session: AsyncSession, item_id: int
) -> list[RecurringOccurrenceOverride]:
    """A series' overrides, soonest first."""
    result = await session.execute(
        select(RecurringOccurrenceOverride)
        .where(RecurringOccurrenceOverride.item_id == item_id)
        .order_by(RecurringOccurrenceOverride.due_date)
    )
    return list(result.scalars().all())


async def override_amounts(
    session: AsyncSession, item_ids: Sequence[int]
) -> dict[int, dict[date, Decimal]]:
    """``{item_id: {due_date: amount}}`` for many series in one query."""
    if not item_ids:
        return {}
    result = await session.execute(
        select(
            RecurringOccurrenceOverride.item_id,
            RecurringOccurrenceOverride.due_date,
            RecurringOccurrenceOverride.amount,
        ).where(RecurringOccurrenceOverride.item_id.in_(list(item_ids)))
    )
    out: dict[int, dict[date, Decimal]] = {}
    for item_id, due_date, amount in result.all():
        out.setdefault(item_id, {})[due_date] = amount
    return out


async def get_occurrence_override(
    session: AsyncSession, item_id: int, due_date: date
) -> RecurringOccurrenceOverride | None:
    result = await session.execute(
        select(RecurringOccurrenceOverride).where(
            RecurringOccurrenceOverride.item_id == item_id,
            RecurringOccurrenceOverride.due_date == due_date,
        )
    )
    return result.scalar_one_or_none()


async def set_override(
    session: AsyncSession, item_id: int, due_date: date, amount: Decimal
) -> RecurringOccurrenceOverride:
    """Create or replace one occurrence's override."""
    override = await get_occurrence_override(session, item_id, due_date)
    if override is None:
        override = RecurringOccurrenceOverride(
            item_id=item_id, due_date=due_date, amount=amount
        )
        session.add(override)
    else:
        override.amount = amount
    await session.flush()
    return override


async def delete_overrides(
    session: AsyncSession, item_id: int, due_dates: Sequence[date] | None = None
) -> None:
    """Remove a series' overrides — every one, or just those on ``due_dates``."""
    stmt = delete(RecurringOccurrenceOverride).where(
        RecurringOccurrenceOverride.item_id == item_id
    )
    if due_dates is not None:
        if not due_dates:
            return
        stmt = stmt.where(RecurringOccurrenceOverride.due_date.in_(list(due_dates)))
    await session.execute(stmt)
    await session.flush()


# ---- labels on series and entries (#0304) ----------------------------------


async def set_item_label(
    session: AsyncSession, item_id: int, label_id: int | None
) -> None:
    """Set (or, with ``None``, clear) a series' one label."""
    await session.execute(
        update(RecurringItem)
        .where(RecurringItem.id == item_id)
        .values(label_id=label_id)
    )
    await session.flush()


async def set_entries_label(
    session: AsyncSession, entry_ids: Iterable[int], label_id: int | None
) -> None:
    """Set (or, with ``None``, clear) the one label of every listed entry."""
    ids = list(dict.fromkeys(entry_ids))
    if not ids:
        return
    await session.execute(
        update(LedgerEntry).where(LedgerEntry.id.in_(ids)).values(label_id=label_id)
    )
    await session.flush()


async def set_entry_label(
    session: AsyncSession, entry_id: int, label_id: int | None
) -> None:
    await set_entries_label(session, [entry_id], label_id)


# ---- ledger entry labels / occurrence links (Phase 3) -----------------------


async def list_entry_labels_many(
    session: AsyncSession, entry_ids: list[int]
) -> dict[int, Label]:
    """Labels for many ledger entries in ONE query (feature #0069 batching).

    Returns ``{entry_id: Label}``; unlabelled entries are absent.
    """
    if not entry_ids:
        return {}
    result = await session.execute(
        select(LedgerEntry.id, Label)
        .join(Label, Label.id == LedgerEntry.label_id)
        .where(LedgerEntry.id.in_(entry_ids))
    )
    return {row[0]: row[1] for row in result.all()}


async def list_labelled_payees(session: AsyncSession) -> list[tuple[int, str, int]]:
    """Return every labelled entry's ``(id, payee, label_id)`` for auto-labelling."""
    result = await session.execute(
        select(LedgerEntry.id, LedgerEntry.payee, LedgerEntry.label_id).where(
            LedgerEntry.label_id.is_not(None)
        )
    )
    return [
        (entry_id, payee, label_id)
        for entry_id, payee, label_id in result.all()
        if label_id is not None
    ]


async def set_entry_label_assignments(
    session: AsyncSession, assignments: list[tuple[int, int]]
) -> None:
    """Apply already-decided ``(entry_id, label_id)`` assignments."""
    if assignments:
        await session.execute(
            update(LedgerEntry),
            [
                {"id": entry_id, "label_id": label_id}
                for entry_id, label_id in assignments
            ],
        )
    await session.flush()


async def get_overrides(
    session: AsyncSession, entry_ids: list[int]
) -> dict[int, LedgerImportOverride]:
    """Import-override snapshots for many entries in ONE query (feature #0069).

    Replaces the per-entry ``get_override`` N+1 in the search results path.
    Returns ``{entry_id: override}``; entries without an override are absent.
    """
    if not entry_ids:
        return {}
    result = await session.execute(
        select(LedgerImportOverride).where(
            LedgerImportOverride.ledger_entry_id.in_(entry_ids)
        )
    )
    return {o.ledger_entry_id: o for o in result.scalars().all()}


async def accepted_link_entry_ids(
    session: AsyncSession, entry_ids: list[int]
) -> set[int]:
    """Which of ``entry_ids`` have an ACCEPTED occurrence link (feature #0069).

    A single batched query replaces the per-entry reconciliation-lookup N+1 in
    the search results path; membership drives ``match_state``.
    """
    if not entry_ids:
        return set()
    result = await session.execute(
        select(LedgerOccurrenceLink.ledger_entry_id).where(
            LedgerOccurrenceLink.ledger_entry_id.in_(entry_ids),
            LedgerOccurrenceLink.status == LinkStatus.ACCEPTED.value,
        )
    )
    return {row[0] for row in result.all()}


async def create_occurrence_link(
    session: AsyncSession,
    *,
    ledger_entry_id: int,
    occurrence_id: int,
    source: str,
    status: str,
) -> LedgerOccurrenceLink:
    link = LedgerOccurrenceLink(
        ledger_entry_id=ledger_entry_id,
        occurrence_id=occurrence_id,
        source=LinkSource(source),
        status=LinkStatus(status),
    )
    session.add(link)
    await session.flush()
    return link


# ---- import matching (Phase 5) ----------------------------------------------


async def list_match_candidates(
    session: AsyncSession, account_id: int
) -> list[matching.MatchCandidate]:
    """The current pending occurrence of every active series on an account.

    One candidate per series (the earliest pending occurrence), flattened to the
    pure :class:`app.matching.MatchCandidate` shape the matcher consumes. Only
    active series count — a deactivated (soft-deleted) series is never proposed.
    """
    rows = (
        await session.execute(
            select(
                RecurringItem,
                RecurringOccurrence,
                Payee,
                RecurringOccurrenceOverride.amount,
            )
            .outerjoin(Payee, Payee.id == RecurringItem.payee_id)
            .join(
                RecurringOccurrence,
                RecurringOccurrence.item_id == RecurringItem.id,
            )
            .outerjoin(
                RecurringOccurrenceOverride,
                and_(
                    RecurringOccurrenceOverride.item_id == RecurringItem.id,
                    RecurringOccurrenceOverride.due_date
                    == RecurringOccurrence.due_date,
                ),
            )
            .where(
                RecurringItem.account_id == account_id,
                RecurringItem.active.is_(True),
                RecurringItem.budget_only.is_(False),
                RecurringItem.to_account_id.is_(None),
                RecurringOccurrence.status == "pending",
            )
            .order_by(RecurringItem.id, RecurringOccurrence.seq)
        )
    ).all()
    # Keep only the earliest (lowest-seq) pending occurrence per series.
    earliest: dict[
        int, tuple[RecurringOccurrence, Payee, RecurringItem, Decimal | None]
    ] = {}
    for item, occurrence, payee, override in rows:
        current = earliest.get(item.id)
        if current is None or occurrence.seq < current[0].seq:
            earliest[item.id] = (occurrence, payee, item, override)
    # The matcher scores the occurrence's effective amount (#0318).
    return [
        matching.MatchCandidate(
            occurrence_id=occurrence.id,
            account_id=item.account_id,
            kind=item.kind.value,
            payee=payee.name,
            scheduled_amount=override if override is not None else item.amount,
            due_date=occurrence.due_date,
        )
        for occurrence, payee, item, override in earliest.values()
    ]


async def delete_auto_proposed_links(
    session: AsyncSession, ledger_entry_id: int
) -> None:
    """Clear a ledger entry's existing auto-proposed links (refresh semantics).

    Re-running the matcher over an entry replaces its old proposal rather than
    accumulating duplicates: any prior ``auto``/``proposed`` link is removed
    before a fresh one is written. Accepted/rejected/superseded history is
    never touched here.
    """
    await session.execute(
        delete(LedgerOccurrenceLink).where(
            LedgerOccurrenceLink.ledger_entry_id == ledger_entry_id,
            LedgerOccurrenceLink.source == LinkSource.AUTO.value,
            LedgerOccurrenceLink.status == LinkStatus.PROPOSED.value,
        )
    )
    await session.flush()


# ---- manual-entry matching (issue #0035) -------------------------------------


async def list_manual_match_candidates(
    session: AsyncSession, account_id: int
) -> list[matching.ManualCandidate]:
    """The account's **unreconciled manual** ledger entries, as match candidates.

    Only ``manual``-source rows count, and a manual entry already linked (as the
    ``manual`` side of any proposed or accepted :class:`LedgerEntryLink`) is
    excluded so it is never proposed twice — the imported entry that will
    reconcile it receives exactly one candidate.
    """
    linked = select(LedgerEntryLink.manual_entry_id).where(
        LedgerEntryLink.manual_entry_id.is_not(None),
        LedgerEntryLink.status.in_(
            [LinkStatus.PROPOSED.value, LinkStatus.ACCEPTED.value]
        ),
    )
    result = await session.execute(
        select(LedgerEntry)
        .where(
            LedgerEntry.account_id == account_id,
            LedgerEntry.source == EntrySource.MANUAL.value,
            LedgerEntry.id.not_in(linked),
        )
        .order_by(LedgerEntry.date, LedgerEntry.id)
    )
    return [
        matching.ManualCandidate(
            entry_id=e.id,
            account_id=e.account_id,
            payee=e.payee,
            amount=e.amount,
            entry_date=e.date,
        )
        for e in result.scalars().all()
    ]


async def create_entry_link(
    session: AsyncSession,
    *,
    imported_entry_id: int,
    manual_entry_id: int,
    source: str,
    status: str,
) -> LedgerEntryLink:
    link = LedgerEntryLink(
        imported_entry_id=imported_entry_id,
        manual_entry_id=manual_entry_id,
        source=LinkSource(source),
        status=LinkStatus(status),
    )
    session.add(link)
    await session.flush()
    return link


async def delete_auto_proposed_entry_links(
    session: AsyncSession, imported_entry_id: int
) -> None:
    """Clear an imported entry's existing auto-proposed manual-entry links.

    Re-running the matcher over an imported entry replaces its old manual
    proposal rather than accumulating duplicates: any prior ``auto``/``proposed``
    link is removed before a fresh one is written. Accepted/rejected history is
    never touched.
    """
    await session.execute(
        delete(LedgerEntryLink).where(
            LedgerEntryLink.imported_entry_id == imported_entry_id,
            LedgerEntryLink.source == LinkSource.AUTO.value,
            LedgerEntryLink.status == LinkStatus.PROPOSED.value,
        )
    )
    await session.flush()


async def get_proposed_entry_link(
    session: AsyncSession, imported_entry_id: int
) -> LedgerEntryLink | None:
    """The imported entry's current **proposed** manual-entry link, if any."""
    result = await session.execute(
        select(LedgerEntryLink)
        .where(
            LedgerEntryLink.imported_entry_id == imported_entry_id,
            LedgerEntryLink.status == LinkStatus.PROPOSED.value,
        )
        .order_by(LedgerEntryLink.id.desc())
    )
    return result.scalars().first()


async def get_manual_match(
    session: AsyncSession, imported_entry_id: int
) -> tuple[LedgerEntryLink, LedgerEntry | None] | None:
    """The imported entry's manual-entry link plus its still-existing manual row.

    Prefers an ``accepted`` link (the manual row is detached/deleted by then, so
    ``manual`` is ``None``) over the most recent ``proposed`` link (where the
    manual row still exists). Returns ``None`` when the entry has no manual
    match. Tuple is ``(link, manual_entry_or_None)``.
    """
    stmt = select(LedgerEntryLink).where(
        LedgerEntryLink.imported_entry_id == imported_entry_id
    )
    for status in (LinkStatus.ACCEPTED.value, LinkStatus.PROPOSED.value):
        result = await session.execute(stmt.where(LedgerEntryLink.status == status))
        row = result.scalars().first()
        if row is not None:
            manual = None
            if row.manual_entry_id is not None:
                manual = await get_ledger_entry(session, row.manual_entry_id)
            return row, manual
    return None


# ---- reconciliation (Phase 6) -----------------------------------------------


async def delete_proposed_links(session: AsyncSession, ledger_entry_id: int) -> None:
    """Clear every proposed link for an entry (refresh semantics, Phase 6).

    Unlike ``delete_auto_proposed_links`` this removes **any** proposed link
    (auto or manual) so a manual re-match fully replaces a prior proposal.
    Accepted/rejected/superseded history is never touched here.
    """
    await session.execute(
        delete(LedgerOccurrenceLink).where(
            LedgerOccurrenceLink.ledger_entry_id == ledger_entry_id,
            LedgerOccurrenceLink.status == LinkStatus.PROPOSED.value,
        )
    )
    await session.flush()


async def list_occurrences_after(
    session: AsyncSession, item_id: int, seq: int
) -> list[RecurringOccurrence]:
    """A series' occurrences later than ``seq``, in order (unmatch, #0428)."""
    result = await session.execute(
        select(RecurringOccurrence)
        .where(RecurringOccurrence.item_id == item_id, RecurringOccurrence.seq > seq)
        .order_by(RecurringOccurrence.seq)
    )
    return list(result.scalars().all())


async def list_ledger_reconciliation_links(
    session: AsyncSession, entry_id: int
) -> tuple[list[LedgerOccurrenceLink], list[LedgerEntryLink]]:
    """Occurrence and import links that depend on this ledger entry."""
    occurrence_links = await session.scalars(
        select(LedgerOccurrenceLink)
        .where(LedgerOccurrenceLink.ledger_entry_id == entry_id)
        .order_by(LedgerOccurrenceLink.id)
    )
    entry_links = await session.scalars(
        select(LedgerEntryLink)
        .where(
            or_(
                LedgerEntryLink.imported_entry_id == entry_id,
                LedgerEntryLink.manual_entry_id == entry_id,
            )
        )
        .order_by(LedgerEntryLink.id)
    )
    return list(occurrence_links), list(entry_links)


async def list_occurrence_links(
    session: AsyncSession, occurrence_ids: Sequence[int]
) -> list[LedgerOccurrenceLink]:
    """Every link, of any status, pointing at one of ``occurrence_ids``."""
    if not occurrence_ids:
        return []
    result = await session.execute(
        select(LedgerOccurrenceLink)
        .where(LedgerOccurrenceLink.occurrence_id.in_(occurrence_ids))
        .order_by(LedgerOccurrenceLink.id)
    )
    return list(result.scalars().all())


async def delete_occurrences(
    session: AsyncSession, occurrence_ids: Sequence[int]
) -> None:
    """Delete occurrences and their links; the link FK has no cascade."""
    if not occurrence_ids:
        return
    await session.execute(
        delete(LedgerOccurrenceLink).where(
            LedgerOccurrenceLink.occurrence_id.in_(occurrence_ids)
        )
    )
    await session.execute(
        delete(RecurringOccurrence).where(RecurringOccurrence.id.in_(occurrence_ids))
    )
    await session.flush()


async def list_accepted_occurrence_links(
    session: AsyncSession, ledger_entry_id: int
) -> list[LedgerOccurrenceLink]:
    """The entry's ``accepted`` occurrence links (at most one, by unique index).

    Returned as bare links, without the occurrence/item/payee join
    ``get_current_reconciliation`` does, because the accept path only needs to
    repoint them (#0235).
    """
    result = await session.execute(
        select(LedgerOccurrenceLink)
        .where(
            LedgerOccurrenceLink.ledger_entry_id == ledger_entry_id,
            LedgerOccurrenceLink.status == LinkStatus.ACCEPTED.value,
        )
        .order_by(LedgerOccurrenceLink.id)
    )
    return list(result.scalars().all())


async def get_current_reconciliation(
    session: AsyncSession, ledger_entry_id: int
) -> (
    tuple[LedgerOccurrenceLink, RecurringOccurrence, RecurringItem, Payee | None] | None
):
    """The entry's active reconciliation link, resolved to its context.

    Prefers the accepted link (at most one per entry) over the most recent
    proposed link; rejected links are ignored (they carry no super row). Returns
    ``None`` when no active link exists. Tuple is ``(link, occurrence, item,
    payee)`` in that order.
    """
    stmt = (
        select(LedgerOccurrenceLink, RecurringOccurrence, RecurringItem, Payee)
        .join(
            RecurringOccurrence,
            RecurringOccurrence.id == LedgerOccurrenceLink.occurrence_id,
        )
        .join(RecurringItem, RecurringItem.id == RecurringOccurrence.item_id)
        .outerjoin(Payee, Payee.id == RecurringItem.payee_id)
        .where(LedgerOccurrenceLink.ledger_entry_id == ledger_entry_id)
        .order_by(LedgerOccurrenceLink.id.desc())
    )
    for status in (LinkStatus.ACCEPTED.value, LinkStatus.PROPOSED.value):
        row = (
            await session.execute(stmt.where(LedgerOccurrenceLink.status == status))
        ).first()
        if row is not None:
            return row[0], row[1], row[2], row[3]
    return None


async def get_occurrence_context(
    session: AsyncSession, occurrence_id: int
) -> tuple[RecurringOccurrence, RecurringItem, Payee | None] | None:
    """Resolve one occurrence to its series + payee (``(occ, item, payee)``)."""
    row = (
        await session.execute(
            select(RecurringOccurrence, RecurringItem, Payee)
            .join(RecurringItem, RecurringItem.id == RecurringOccurrence.item_id)
            .outerjoin(Payee, Payee.id == RecurringItem.payee_id)
            .where(RecurringOccurrence.id == occurrence_id)
        )
    ).first()
    if row is None:
        return None
    return row[0], row[1], row[2]


async def get_recurring_with_payee(
    session: AsyncSession, item_id: int
) -> tuple[RecurringItem, Payee | None] | None:
    """Resolve a series to its payee (``(item, payee)``), or ``None``."""
    row = (
        await session.execute(
            select(RecurringItem, Payee)
            .outerjoin(Payee, Payee.id == RecurringItem.payee_id)
            .where(RecurringItem.id == item_id)
        )
    ).first()
    if row is None:
        return None
    return row[0], row[1]


# ---- AI Chat (feature #0044) --------------------------------------------------


async def get_mcp_access(session: AsyncSession) -> McpAccess | None:
    return await session.get(McpAccess, 1)


async def update_mcp_access(
    session: AsyncSession,
    *,
    expected: UUID | None,
    generation: UUID,
    verifier: bytes,
) -> bool:
    """Apply a Settings change only to the generation the Admin saw."""
    values = {"generation": generation, "verifier": verifier}
    if expected is None:
        statement = (
            sqlite_insert(McpAccess)
            .values(id=1, **values)
            .on_conflict_do_nothing(index_elements=[McpAccess.id])
            .returning(McpAccess.id)
        )
        return await session.scalar(statement) is not None
    return (
        await session.scalar(
            update(McpAccess)
            .where(McpAccess.id == 1, McpAccess.generation == expected)
            .values(**values)
            .returning(McpAccess.id)
        )
        is not None
    )


async def get_application_settings(session: AsyncSession) -> ApplicationSettings:
    """Return the durable singleton, creating defaults for unmigrated fixtures."""
    row = await session.get(ApplicationSettings, 1)
    if row is None:
        row = ApplicationSettings(id=1)
        session.add(row)
        await session.flush()
    return row


async def update_application_settings(
    session: AsyncSession, updates: dict[str, object]
) -> ApplicationSettings:
    """Apply already-validated updates to the per-file settings row (#0425).

    Only the two settings that belong to one set of books live here; every
    other setting is in the app-wide settings file (:mod:`app.settings_file`).
    Every caller validates first, so this writes what it is given and refuses
    a name it does not recognize.
    """
    row = await get_application_settings(session)
    for name, value in updates.items():
        if name == "query_financial_data_enabled":
            row.query_financial_data_enabled = bool(value)
        elif name == "local_timezone":
            row.local_timezone = str(value)
        else:
            raise ValueError(f"{name} is not a per-file setting")
    await session.flush()
    return row


async def list_chat_sessions(session: AsyncSession) -> list[ChatSession]:
    """All active (non-archived) chat sessions, most recently updated first
    (sidebar default). Soft-deleted sessions are hidden from the UI."""
    result = await session.execute(
        select(ChatSession)
        .where(ChatSession.archived.is_(False), ChatSession.mcp.is_(False))
        .order_by(ChatSession.updated_at.desc(), ChatSession.id.desc())
    )
    return list(result.scalars().all())


async def count_chat_messages_by_session(
    session: AsyncSession, session_ids: list[int]
) -> dict[int, int]:
    """Message counts for a bounded session set, returned in one query."""
    if not session_ids:
        return {}
    result = await session.execute(
        select(ChatMessage.session_id, func.count(ChatMessage.id))
        .where(ChatMessage.session_id.in_(session_ids))
        .group_by(ChatMessage.session_id)
    )
    return dict(result.tuples().all())


async def create_chat_session(
    session: AsyncSession,
    *,
    title: str | None,
    search_enabled: bool,
    tools_enabled: bool = False,
    mcp: bool = False,
) -> ChatSession:
    chat_session = ChatSession(
        title=title, search_enabled=search_enabled, tools_enabled=tools_enabled, mcp=mcp
    )
    session.add(chat_session)
    await session.flush()
    return chat_session


async def get_chat_session(
    session: AsyncSession, session_id: int
) -> ChatSession | None:
    """Fetch an active (non-archived) session by id.

    Returns ``None`` for archived sessions so every session-scoped API endpoint
    (update, messages, send) treats a soft-deleted session as not-found, hiding
    it from the UI while its rows remain on disk for training.
    """
    result = await session.execute(
        select(ChatSession).where(
            ChatSession.id == session_id,
            ChatSession.archived.is_(False),
            ChatSession.mcp.is_(False),
        )
    )
    return result.scalar_one_or_none()


async def update_chat_session(
    session: AsyncSession, chat_session: ChatSession, updates: dict[str, object]
) -> ChatSession:
    """Apply field updates to a chat session (title and/or toggles)."""
    if "title" in updates:
        value = updates["title"]
        chat_session.title = None if value is None else str(value)
    if updates.get("search_enabled") is not None:
        chat_session.search_enabled = bool(updates["search_enabled"])
    if updates.get("tools_enabled") is not None:
        chat_session.tools_enabled = bool(updates["tools_enabled"])
    await session.flush()
    return chat_session


async def delete_chat_session(session: AsyncSession, session_id: int) -> bool:
    """Soft-delete a chat session: mark it ``archived`` (hidden from the UI).

    The session row, its ``chat_messages``, and ``chat_tool_calls`` audit rows
    are all retained so the data stays available for training. Idempotent —
    archiving an already-archived session returns ``True``.
    """
    chat_session = await session.get(ChatSession, session_id)
    if chat_session is None or chat_session.mcp:
        return False
    chat_session.archived = True
    await session.flush()
    return True


async def list_chat_messages(
    session: AsyncSession, session_id: int
) -> list[ChatMessage]:
    """A session's messages in chronological order (multi-turn history, AC.4)."""
    result = await session.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.created_at, ChatMessage.id)
    )
    return list(result.scalars().all())


async def create_chat_upload(
    session: AsyncSession,
    *,
    session_id: int,
    name: str,
    media_type: str,
    size_bytes: int,
    sha256: str,
    importable: str | None,
) -> ChatUpload:
    """Record one file the user attached to a chat (#0413)."""
    upload = ChatUpload(
        session_id=session_id,
        name=name,
        media_type=media_type,
        size_bytes=size_bytes,
        sha256=sha256,
        importable=importable,
    )
    session.add(upload)
    await session.flush()
    return upload


async def list_chat_uploads(session: AsyncSession, session_id: int) -> list[ChatUpload]:
    """A session's uploads, oldest first."""
    result = await session.execute(
        select(ChatUpload)
        .where(ChatUpload.session_id == session_id)
        .order_by(ChatUpload.created_at, ChatUpload.id)
    )
    return list(result.scalars().all())


async def get_chat_upload(
    session: AsyncSession, session_id: int, upload_id: int
) -> ChatUpload | None:
    """One upload, only if it belongs to ``session_id``."""
    result = await session.execute(
        select(ChatUpload).where(
            ChatUpload.id == upload_id, ChatUpload.session_id == session_id
        )
    )
    return result.scalar_one_or_none()


async def delete_chat_uploads(session: AsyncSession, session_id: int) -> None:
    """Remove every upload row of a session (its files go with the folder)."""
    await session.execute(delete(ChatUpload).where(ChatUpload.session_id == session_id))


async def list_chat_turns(session: AsyncSession, session_id: int) -> list[ChatTurn]:
    result = await session.execute(
        select(ChatTurn)
        .where(ChatTurn.session_id == session_id)
        .order_by(ChatTurn.created_at, ChatTurn.id)
    )
    return list(result.scalars().all())


async def add_chat_message(
    session: AsyncSession,
    *,
    session_id: int,
    role: ChatRole,
    content: str,
    activity: list[dict[str, object]] | None = None,
    turn_id: int | None = None,
    web_citations: list[dict[str, object]] | None = None,
) -> ChatMessage:
    chat_message = ChatMessage(
        session_id=session_id,
        turn_id=turn_id,
        role=role,
        content=content,
        activity=activity,
        web_citations=web_citations,
    )
    session.add(chat_message)
    # Session recency means message recency. Tool-only activity deliberately
    # does not touch this timestamp (#0126).
    chat_session = await session.get(ChatSession, session_id)
    if chat_session is not None:
        chat_session.updated_at = models_utcnow()
    await session.flush()
    return chat_message


async def create_chat_turn(session: AsyncSession, session_id: int) -> ChatTurn | None:
    """Create the sole active turn, serializing contenders on the parent row."""
    parent = (
        await session.execute(
            select(ChatSession)
            .where(
                ChatSession.id == session_id,
                ChatSession.archived.is_(False),
                ChatSession.mcp.is_(False),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if parent is None:
        return None
    active = (
        await session.execute(
            select(ChatTurn).where(
                ChatTurn.session_id == session_id,
                ChatTurn.status == ChatTurnStatus.ACTIVE,
            )
        )
    ).scalar_one_or_none()
    if active is not None:
        return None
    turn = ChatTurn(session_id=session_id, status=ChatTurnStatus.ACTIVE)
    session.add(turn)
    await session.flush()
    return turn


async def finish_chat_turn(
    session: AsyncSession,
    turn_id: int,
    status: ChatTurnStatus,
    *,
    error_code: str | None = None,
) -> None:
    turn = await session.get(ChatTurn, turn_id)
    if turn is not None and turn.status == ChatTurnStatus.ACTIVE:
        turn.status = status
        turn.error_code = error_code
        await session.flush()


async def cancel_chat_turn(
    session: AsyncSession,
    session_id: int,
    turn_id: int,
    *,
    error_code: str = "user_cancelled",
) -> ChatTurn | None:
    """Cancel a session-owned active turn and invalidate pending tool calls.

    The turn row lock is shared with the approved-write path, making the
    cancellation/write boundary atomic from the database's point of view.
    Already-terminal turns are returned unchanged so repeated Stop requests are
    idempotent.
    """
    turn = (
        await session.execute(
            select(ChatTurn)
            .where(ChatTurn.id == turn_id, ChatTurn.session_id == session_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if turn is None:
        return None
    if turn.status == ChatTurnStatus.ACTIVE:
        turn.status = ChatTurnStatus.CANCELLED
        turn.error_code = error_code
        await session.execute(
            update(ChatToolCall)
            .where(
                ChatToolCall.turn_id == turn_id,
                ChatToolCall.terminal_status == "pending",
            )
            .values(terminal_status="cancelled", error_code=error_code)
        )
        await session.flush()
    return turn


async def recover_orphaned_chat_turns(session: AsyncSession) -> None:
    """Fail active turns and cancel their pending grants after process restart."""
    active_ids = list(
        (
            await session.execute(
                select(ChatTurn.id).where(ChatTurn.status == ChatTurnStatus.ACTIVE)
            )
        ).scalars()
    )
    if not active_ids:
        return
    await session.execute(
        update(ChatTurn)
        .where(ChatTurn.id.in_(active_ids))
        .values(status=ChatTurnStatus.FAILED, error_code="process_restarted")
    )
    await session.execute(
        update(ChatToolCall)
        .where(
            ChatToolCall.turn_id.in_(active_ids),
            ChatToolCall.terminal_status == "pending",
        )
        .values(terminal_status="cancelled", error_code="process_restarted")
    )


async def create_chat_tool_call(
    session: AsyncSession,
    *,
    session_id: int,
    tool_name: str,
    args: dict[str, object],
    kind: str,
    safety_verdict: str,
    turn_id: int | None = None,
) -> ChatToolCall:
    """Insert a pending audit row (decision ``none``, not executed). Commit by
    the caller so a stream of updates is one transaction."""
    row = ChatToolCall(
        session_id=session_id,
        turn_id=turn_id,
        tool_name=tool_name,
        args=args,
        kind=kind,
        safety_verdict=safety_verdict,
        human_decision="none",
        executed=False,
    )
    session.add(row)
    await session.flush()
    return row


async def update_chat_tool_call_decision(
    session: AsyncSession,
    chat_tool_call_id: int,
    *,
    human_decision: str,
    executed: bool,
    terminal_status: str | None = None,
    error_code: str | None = None,
    approval_selection: dict[str, object] | None = None,
) -> None:
    """Record the human decision + executed flag on an audit row (no-op when the
    row is already gone)."""
    row = await session.get(ChatToolCall, chat_tool_call_id)
    if row is None:
        return
    row.human_decision = human_decision
    row.executed = executed
    if approval_selection is not None:
        row.approval_selection = approval_selection
    if terminal_status is not None:
        row.terminal_status = terminal_status
        row.error_code = error_code
    await session.flush()


async def update_chat_tool_call_outcome(
    session: AsyncSession,
    chat_tool_call_id: int,
    *,
    terminal_status: str,
    error_code: str | None = None,
) -> None:
    """Finish an audit row without ever rewriting its submitted ``args``."""
    row = await session.get(ChatToolCall, chat_tool_call_id)
    if row is None:
        return
    row.terminal_status = terminal_status
    row.error_code = error_code
    await session.flush()


async def update_chat_tool_call_assessment(
    session: AsyncSession,
    chat_tool_call_id: int,
    *,
    safety_verdict: str,
) -> None:
    """Update only the post-validation assessment; arguments stay immutable."""
    row = await session.get(ChatToolCall, chat_tool_call_id)
    if row is None:
        return
    row.safety_verdict = safety_verdict
    await session.flush()


# ---- agentic memory (feature #0044 family) -----------------------------------


# The FTS5 table, by name only: its hidden column of the same name is what
# ``MATCH`` and ``bm25()`` take, and its rowid is ``memories.id``.
_memories_fts = table(MEMORY_FTS_TABLE, column("rowid"), column(MEMORY_FTS_TABLE))


async def create_memory(
    session: AsyncSession,
    *,
    content: str,
    kind: str = "fact",
    origin_session_id: int | None = None,
    importance: int = 0,
) -> Memory:
    """Insert a memory row and return it flushed with id.

    A trigger indexes the content in ``memories_fts`` (``docs/database.md``).
    """
    memory = Memory(
        content=content,
        kind=kind,
        origin_session_id=origin_session_id,
        importance=importance,
    )
    session.add(memory)
    await session.flush()
    return memory


async def search_memories(
    session: AsyncSession,
    *,
    query: str,
    limit: int,
    archived: bool = False,
) -> list[tuple[Memory, float]]:
    """The ``limit`` memories that best match *query*, best first, with scores.

    Ranked by FTS5 ``bm25``; the score returned is its negation, so higher is
    more relevant. Ties break on id. A query with no searchable term matches
    nothing (:func:`app.memory.memory_match_expression`). Excludes archived rows
    unless ``archived`` is True.
    """
    expression = memory_match_expression(query)
    if expression is None or limit < 1:
        return []
    rank = func.bm25(literal_column(MEMORY_FTS_TABLE))
    stmt = (
        select(Memory, rank)
        .join(_memories_fts, _memories_fts.c.rowid == Memory.id)
        .where(
            _memories_fts.c[MEMORY_FTS_TABLE].match(expression),
            Memory.archived.is_(archived),
        )
        .order_by(rank, Memory.id)
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    return [(memory, -float(score)) for memory, score in rows]


async def get_memory(session: AsyncSession, memory_id: int) -> Memory | None:
    return await session.get(Memory, memory_id)


async def archive_memory(session: AsyncSession, memory_id: int) -> bool:
    """Soft-delete a memory (set ``archived``); return False when not found."""
    memory = await session.get(Memory, memory_id)
    if memory is None:
        return False
    memory.archived = True
    await session.flush()
    return True


async def list_recent_memories(
    session: AsyncSession, *, limit: int, include_archived: bool = False
) -> list[Memory]:
    """Most-recently-created memories (unarchived by default) — for tests/DIAG."""
    stmt = (
        select(Memory)
        .where(
            Memory.archived.is_(True)
            if include_archived
            else Memory.archived.is_(False)
        )
        .order_by(Memory.created_at.desc(), Memory.id.desc())
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars().all())


async def count_memories(session: AsyncSession) -> int:
    """Total memory rows (archived + unarchived) — useful for tests."""
    return int(
        (await session.execute(select(func.count()).select_from(Memory))).scalar_one()
    )


async def count_visible_memories(
    session: AsyncSession, *, include_archived: bool = False
) -> int:
    """Total memories the Settings Memories tab would list (#0203)."""
    stmt = select(func.count()).select_from(Memory)
    if not include_archived:
        stmt = stmt.where(Memory.archived.is_(False))
    return int((await session.execute(stmt)).scalar_one())


async def list_memories_page(
    session: AsyncSession,
    *,
    limit: int,
    offset: int = 0,
    include_archived: bool = False,
) -> list[tuple[Memory, str | None]]:
    """One bounded page of memories, newest first, with their origin session.

    Returns ``(memory, origin session title)``; the memory's own
    ``origin_session_id`` is what the UI opens the conversation by. Both are
    ``None`` when the memory was never attributed to a session or when that
    session has since been deleted (the FK is ``ON DELETE SET NULL``), which the
    row renders without a link rather than breaking on.
    """
    stmt = (
        select(Memory, ChatSession.title)
        .join(ChatSession, ChatSession.id == Memory.origin_session_id, isouter=True)
        .order_by(Memory.created_at.desc(), Memory.id.desc())
        .limit(limit)
        .offset(offset)
    )
    if not include_archived:
        stmt = stmt.where(Memory.archived.is_(False))
    rows = (await session.execute(stmt)).all()
    return [(row[0], row[1]) for row in rows]


async def load_private_snapshot(
    session: AsyncSession, snapshot: dict[str, list[dict[str, Any]]]
) -> None:
    """Load an explicit developer snapshot into a migrated empty file (#0344)."""
    from app.db import Base

    for target_table in Base.metadata.tables.values():
        count = await session.scalar(select(func.count()).select_from(target_table))
        if count and target_table.name != "application_settings":
            raise ValueError("private snapshot requires an empty destination")
    await session.execute(text("PRAGMA defer_foreign_keys=ON"))
    await session.execute(delete(ApplicationSettings))
    for name, rows in snapshot.items():
        target_table = Base.metadata.tables[name]
        for offset in range(0, len(rows), 500):
            batch = [
                {
                    key: null()
                    if value is None and isinstance(target_table.c[key].type, JSON)
                    else value
                    for key, value in row.items()
                }
                for row in rows[offset : offset + 500]
            ]
            await session.execute(insert(target_table), batch)


async def verify_private_snapshot_fts(session: AsyncSession) -> None:
    """Check the migration-built FTS index against its external content."""
    await session.execute(
        text(
            "INSERT INTO memories_fts(memories_fts, rank) VALUES ('integrity-check', 1)"
        )
    )


async def insert_private_snapshot_probe(
    session: AsyncSession, account: Account
) -> None:
    """Exercise ordinary ID allocation inside the caller's rolled-back savepoint."""
    session.add(account)
    await session.flush()


def _budget_eligible() -> list[Any]:
    linked_transfer = exists(
        select(Transfer.id).where(
            or_(
                Transfer.from_entry_id == LedgerEntry.id,
                Transfer.to_entry_id == LedgerEntry.id,
            )
        )
    )
    return [LedgerEntry.kind != EntryKind.TRANSFER, ~linked_transfer]


async def list_budget_entries(
    session: AsyncSession, *, start: date, end: date
) -> list[LedgerEntry]:
    """Each in-span ledger entry once, excluding both kinds and linked transfers."""
    result = await session.execute(
        select(LedgerEntry)
        .where(
            LedgerEntry.date >= start,
            LedgerEntry.date <= end,
            *_budget_eligible(),
        )
        .order_by(LedgerEntry.date, LedgerEntry.id)
    )
    return list(result.scalars().all())


async def get_session_report(
    session: AsyncSession, session_id: int, *, mcp: bool = False
) -> ChatReport | None:
    """Only an active owning session exposes its report."""
    result = await session.execute(
        select(ChatReport)
        .join(ChatSession, ChatSession.id == ChatReport.session_id)
        .where(
            ChatReport.session_id == session_id,
            ChatSession.archived.is_(False),
            ChatSession.mcp.is_(mcp),
        )
    )
    return result.scalar_one_or_none()


async def get_session_report_revision(
    session: AsyncSession, session_id: int, revision: int, *, mcp: bool = False
) -> ChatReportRevision | None:
    result = await session.execute(
        select(ChatReportRevision)
        .join(ChatReport, ChatReport.id == ChatReportRevision.report_id)
        .join(ChatSession, ChatSession.id == ChatReport.session_id)
        .where(
            ChatReport.session_id == session_id,
            ChatSession.archived.is_(False),
            ChatSession.mcp.is_(mcp),
            ChatReportRevision.revision == revision,
        )
    )
    return result.scalar_one_or_none()


async def append_report_revision(
    session: AsyncSession,
    *,
    session_id: int,
    expected_revision: int,
    content: str,
    title: str | None,
    findings: list[dict[str, object]],
    turn_id: int | None,
    keep: int,
    mcp: bool = False,
) -> ChatReportRevision | None:
    """Claim a revision atomically; return None on stale or unavailable ownership."""
    owned_turn = (
        exists().where(
            ChatTurn.id == turn_id,
            ChatTurn.session_id == session_id,
            ChatTurn.status == ChatTurnStatus.ACTIVE,
        )
        if turn_id is not None
        else literal_column("1")
    )
    active = select(ChatSession.id).where(
        ChatSession.id == session_id,
        ChatSession.archived.is_(False),
        ChatSession.mcp.is_(mcp),
        owned_turn,
    )
    if expected_revision == 0:
        await session.execute(
            sqlite_insert(ChatReport)
            .from_select(["session_id"], active)
            .on_conflict_do_nothing(index_elements=["session_id"])
        )
    report_id = await session.scalar(
        update(ChatReport)
        .where(
            ChatReport.session_id == session_id,
            ChatReport.current_revision == expected_revision,
            exists(active),
            owned_turn,
        )
        .values(current_revision=expected_revision + 1, updated_at=func.now())
        .returning(ChatReport.id)
        .execution_options(synchronize_session="fetch")
    )
    if report_id is None:
        return None
    stored = ChatReportRevision(
        report_id=report_id,
        revision=expected_revision + 1,
        content=content,
        bytes=len(content.encode("utf-8")),
        title=title,
        review_findings=findings,
        turn_id=turn_id,
    )
    session.add(stored)
    await session.execute(
        delete(ChatReportRevision).where(
            ChatReportRevision.report_id == report_id,
            ChatReportRevision.revision <= expected_revision + 1 - keep,
        )
    )
    await session.flush()
    return stored


async def record_report_render(
    session: AsyncSession,
    *,
    session_id: int,
    revision: int,
    status: str,
    diagnostics: list[dict[str, object]],
) -> bool:
    """Store observations only while the report's owning session remains active."""
    owned = (
        select(ChatReport.id)
        .join(ChatSession, ChatSession.id == ChatReport.session_id)
        .where(
            ChatReport.session_id == session_id,
            ChatSession.archived.is_(False),
            ChatSession.mcp.is_(False),
        )
    )
    stored = await session.scalar(
        update(ChatReportRevision)
        .where(
            ChatReportRevision.report_id.in_(owned),
            ChatReportRevision.revision == revision,
        )
        .values(
            render_status=status, render_diagnostics=diagnostics, rendered_at=func.now()
        )
        .returning(ChatReportRevision.id)
    )
    return stored is not None


async def list_session_report_revisions(
    session: AsyncSession, session_id: int
) -> list[ChatReportRevision]:
    result = await session.execute(
        select(ChatReportRevision)
        .join(ChatReport, ChatReport.id == ChatReportRevision.report_id)
        .join(ChatSession, ChatSession.id == ChatReport.session_id)
        .where(
            ChatSession.id == session_id,
            ChatSession.archived.is_(False),
            ChatSession.mcp.is_(False),
        )
        .order_by(ChatReportRevision.revision)
    )
    return list(result.scalars().all())


# ---- saved grid layouts (#0437) ----------------------------------------------


async def list_grid_layouts(session: AsyncSession) -> dict[str, GridLayout]:
    """Every saved grid layout in this file, keyed by grid id."""
    rows = (await session.scalars(select(GridLayout))).all()
    return {row.grid_id: row for row in rows}


async def put_grid_layout(
    session: AsyncSession, grid_id: str, layout: dict[str, object]
) -> GridLayout:
    """Replace one grid's layout, validated here so no path stores a bad one.

    Raises :class:`app.grid_layouts.GridLayoutError` for an unknown grid id or
    a layout that is not one; widths are clamped rather than refused.
    """
    grid_layouts.check_grid_id(grid_id)
    document = dict(grid_layouts.normalize_layout(layout))
    row = await session.get(GridLayout, grid_id)
    if row is None:
        row = GridLayout(grid_id=grid_id, layout=document)
        session.add(row)
    else:
        row.layout = document
        row.updated_at = models_utcnow()
    await session.flush()
    return row


async def delete_grid_layout(session: AsyncSession, grid_id: str) -> None:
    """Forget one grid's layout so it returns to its defaults."""
    grid_layouts.check_grid_id(grid_id)
    await session.execute(delete(GridLayout).where(GridLayout.grid_id == grid_id))


async def get_money_import_record(session: AsyncSession) -> MoneyImportRecord | None:
    """Read the completed Money import, if any."""
    return await session.get(MoneyImportRecord, 1)


async def claim_money_import(
    session: AsyncSession, filename: str | None
) -> MoneyImportRecord | None:
    """Reserve the singleton in the caller's transaction; concurrent writers serialize."""
    return await session.scalar(
        sqlite_insert(MoneyImportRecord)
        .values(id=1, filename=filename)
        .on_conflict_do_nothing(index_elements=[MoneyImportRecord.id])
        .returning(MoneyImportRecord)
    )
