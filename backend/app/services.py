"""Service layer — orchestrates domain operations across repositories and the
pure derivations. No SQL here, and no business logic in the routers.

The two import paths are:

* :func:`preview_import` — parse a QFX upload and report the detected source
  identifiers plus whether that identifier set is already bound to an account.
* :func:`commit_import` — parse, create the binding if absent, plan the insert
  vs skip split, persist, and record an ``imports`` row.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date
from decimal import Decimal
from typing import Any, Literal, cast

from sqlalchemy.ext.asyncio import AsyncSession

import app.matching as matching
import app.repositories as repo
from app import cadence as cadence_mod
from app import clock, importmoney
from app import ofx as ofx_mod
from app.autolabel import LabelledPayee, infer_label_id
from app.cadence import cadence as cadence_pair
from app.importplan import plan_import
from app.models import (
    Account,
    AccountKind,
    EntryKind,
    EntrySource,
    IdentifierKind,
    Label,
    LedgerEntry,
    LedgerOccurrenceLink,
    LinkSource,
    LinkStatus,
    OccurrenceStatus,
    Payee,
    RecurringItem,
    RecurringKind,
    RecurringOccurrence,
)
from app.money import infer_opening_balance, round_money, to_decimal
from app.ofx import OfxStatement, parse_ofx
from app.recurring import (
    advance,
    effective_amount,
    occurrence_amount,
    occurrence_dates,
    overdue_days,
    pending_after_elapsed,
    surviving_override_dates,
)
from app.schemas import (
    EntryLinkOut,
    ImportIdentifier,
    ImportMoneyAccount,
    ImportMoneyCommitAccount,
    ImportMoneyCommitResponse,
    ImportMoneyParseResponse,
    ImportMoneySeries,
    ImportMoneyStatus,
    ImportParseResponse,
    ImportSummary,
    ImportTxn,
    LabelOut,
    ReconciliationOut,
    RecurringGridRow,
    RecurringOccurrenceOut,
    RecurringOccurrencesOut,
)

ParsedFile = tuple[OfxStatement, ImportIdentifier, IdentifierKind]

# Which midinero account kinds a parsed statement may be imported into, keyed by
# the statement's :attr:`OfxStatement.source_kind` (story #0177). A HELOC arrives
# in the *bank* container marked ``ACCTTYPE=CREDITLINE``, so an ordinary bank
# statement and a credit line share a container but never share an account: a
# checking export cannot land in a HELOC, and a HELOC export cannot land in
# checking, savings, or a credit card.
_ACCEPTED_ACCOUNT_KINDS: dict[str, frozenset[AccountKind]] = {
    ofx_mod.SOURCE_BANK: frozenset({AccountKind.CHECKING, AccountKind.SAVINGS}),
    ofx_mod.SOURCE_CREDIT: frozenset({AccountKind.CREDIT}),
    ofx_mod.SOURCE_CREDIT_LINE: frozenset({AccountKind.HELOC}),
}

# The account kind created for a first import of each source kind (a bank
# statement seeds a checking account; the user can still change it afterwards).
_NEW_ACCOUNT_KIND: dict[str, AccountKind] = {
    ofx_mod.SOURCE_BANK: AccountKind.CHECKING,
    ofx_mod.SOURCE_CREDIT: AccountKind.CREDIT,
    ofx_mod.SOURCE_CREDIT_LINE: AccountKind.HELOC,
}

_MISROUTED_MESSAGE: dict[str, str] = {
    ofx_mod.SOURCE_BANK: (
        "a bank statement must be imported into a checking or savings account"
    ),
    ofx_mod.SOURCE_CREDIT: (
        "a credit-card statement must be imported into a credit account"
    ),
    ofx_mod.SOURCE_CREDIT_LINE: (
        "a credit-line (HELOC) statement must be imported into a HELOC account"
    ),
}


def new_account_kind_for(stmt: OfxStatement) -> AccountKind:
    """The account kind a first import of *stmt* should create (pure)."""
    return _NEW_ACCOUNT_KIND[stmt.source_kind]


def require_matching_account_kind(stmt: OfxStatement, account: Account) -> None:
    """Reject a statement aimed at the wrong kind of account (pure check).

    An account's kind must match the source statement, so a card statement can
    never be mislabeled as a bank account, and a HELOC's draws and payments can
    never land in a checking account where their signs would read backwards.
    """
    account_kind = (
        account.kind
        if isinstance(account.kind, AccountKind)
        else AccountKind(account.kind)
    )
    if account_kind not in _ACCEPTED_ACCOUNT_KINDS[stmt.source_kind]:
        raise ValueError(_MISROUTED_MESSAGE[stmt.source_kind])


@dataclass(frozen=True)
class LedgerEdit:
    """A prepared ledger mutation (create or update) as typed fields."""

    entry_date: date
    amount: Decimal
    payee: str
    memo: str | None = None
    check_num: str | None = None


# ---- import -----------------------------------------------------------------


def parse_file(data: bytes) -> ParsedFile:
    """Decode raw upload bytes and parse them into an OFX statement (pure)."""
    text = data.decode("utf-8", errors="replace")
    stmt = parse_ofx(text)
    kind = IdentifierKind.BANK if stmt.kind == "bank" else IdentifierKind.CREDIT
    identifier = ImportIdentifier(
        kind=kind,
        routing_number=stmt.routing_number,
        account_number=stmt.account_number,
        institution_id=stmt.institution_id,
    )
    return stmt, identifier, kind


async def preview_import(session: AsyncSession, data: bytes) -> ImportParseResponse:
    """Parse an upload into a preview, flagging an existing binding if any."""
    stmt, identifier, _kind = parse_file(data)
    bound_account_id = None
    if identifier.account_number:
        existing = await repo.get_identifier(
            session,
            kind=identifier.kind.value,
            routing_number=identifier.routing_number,
            account_number=identifier.account_number,
        )
        bound_account_id = existing.account_id if existing is not None else None
    txns = [
        ImportTxn(
            trntype=t.trntype,
            date=t.date,
            amount=str(t.amount),
            fitid=t.fitid,
            name=t.name,
            memo=t.memo,
            check_num=t.check_num,
        )
        for t in stmt.transactions
    ]
    total = sum((t.amount for t in stmt.transactions), Decimal("0"))
    return ImportParseResponse(
        repeat_warning=await repeat_import_warning(
            session, data, stmt=stmt, account_id=bound_account_id
        ),
        kind=identifier.kind,
        source_kind=cast(Literal["bank", "credit", "heloc"], stmt.source_kind),
        account_kind=new_account_kind_for(stmt),
        identifiers=identifier,
        institution_id=identifier.institution_id,
        transactions=txns,
        transaction_count=len(txns),
        total_amount=str(total),
        bound_account_id=bound_account_id,
    )


def _date_span(stmt: OfxStatement) -> tuple[date | None, date | None]:
    dates = [t.date for t in stmt.transactions]
    return (min(dates), max(dates)) if dates else (None, None)


async def repeat_import_warning(
    session: AsyncSession,
    data: bytes,
    *,
    stmt: OfxStatement | None = None,
    account_id: int | None = None,
) -> str | None:
    """Say so when this file, or its account and dates, was imported before (#0417).

    ``account_id`` is the account the statement is bound to, when it is.
    """
    first, last = _date_span(stmt) if stmt is not None else (None, None)
    found = await repo.find_repeat_import(
        session,
        sha256=hashlib.sha256(data).hexdigest(),
        account_id=account_id,
        first_date=first,
        last_date=last,
    )
    if found is None:
        return None
    record, account_name, match = found
    when = record.imported_at.date().isoformat()
    if match == "file":
        return f"This file was already imported into {account_name} on {when}."
    return (
        f"A statement for {account_name} covering {first} to {last} was already "
        f"imported on {when}. Transactions already in the ledger are skipped."
    )


async def commit_import(
    session: AsyncSession, data: bytes, account_id: int
) -> ImportSummary:
    """Commit an upload to an account, binding identifiers on first import."""
    stmt, identifier, _kind = parse_file(data)
    account = await repo.get_account(session, account_id)
    if account is None:
        raise LookupError(f"account {account_id} does not exist")

    require_matching_account_kind(stmt, account)

    # Create the identifier binding on first import (pick-target flow).
    #
    # A midinero account represents exactly one financial source (one card, or
    # one bank account). Once it is bound to an identifier, it must only ever
    # accept statements from that same source — never a second, different card,
    # which would quietly merge two sources under one (stale) opening balance.
    bound = None
    if identifier.account_number:
        bound = await repo.get_identifier(
            session,
            kind=identifier.kind.value,
            routing_number=identifier.routing_number,
            account_number=identifier.account_number,
        )
        existing_ids = await repo.list_identifiers(session, account_id)
        if bound is not None and bound.account_id != account_id:
            # This source already belongs to a different account — don't let the
            # same card/bank silently land in two accounts.
            raise ValueError(
                "this statement is already bound to a different account; "
                "import it into that account instead"
            )
        if bound is None and existing_ids:
            # The account is bound to a different source than this statement.
            raise ValueError(
                "this statement is from a different card or bank account than "
                "this account is already linked to; create a new account instead"
            )
        if bound is None:
            bound = await repo.create_identifier(
                session,
                account_id=account_id,
                kind=identifier.kind.value,
                routing_number=identifier.routing_number,
                account_number=identifier.account_number,
                institution_id=identifier.institution_id,
            )

    # A truly-empty account is the "seed with recent history" case: the OFX
    # statement's closing (ledger) balance anchors the client-side opening
    # balance so current balance and running balances are correct even without
    # the account's full transaction history.
    first_import = (await repo.count_ledger_entries(session, account_id)) == 0

    existing_fitids = await repo.get_existing_fitids(session, account_id)
    existing_contents = await repo.list_existing_content_keys(session, account_id)
    plan = plan_import(stmt.transactions, existing_fitids, existing_contents)

    import_batch = await repo.create_import_batch(session, source="qfx")
    first_date, last_date = _date_span(stmt)
    import_record = await repo.create_import(
        session,
        account_id=account_id,
        batch_id=import_batch.id,
        identifier_id=bound.id if bound is not None else None,
        inserted_count=len(plan.to_insert),
        skipped_count=len(plan.skipped),
        sha256=hashlib.sha256(data).hexdigest(),
        first_date=first_date,
        last_date=last_date,
    )
    entries = await repo.insert_entries(
        session, account_id, import_record.id, list(plan.to_insert)
    )
    await auto_label_imported_entries(session, entries)
    if first_import and stmt.ledger_balance is not None:
        inserted_sum = sum((t.amount for t in plan.to_insert), Decimal("0"))
        account.opening_balance = infer_opening_balance(
            stmt.ledger_balance, inserted_sum
        )

    # A credit-card import records the bank's authoritative "what is owed"
    # (LEDGERBAL) and its as-of date (DTASOF) onto the card — the forecast
    # anchor for the card's two-payoff line, kept separate from the
    # ledger-derived balance because Chase's reported balance already nets out
    # early/pre-due-date payments.
    if stmt.kind == "credit" and stmt.ledger_balance is not None:
        account.statement_balance = stmt.ledger_balance
        account.statement_balance_asof = stmt.ledger_balance_asof

    # Propose at most one link per new entry and per bill or manual entry, the
    # highest score winning a contested one (#0041, #0440). Runs before commit.
    await propose_links_for_entries(session, account_id, entries)

    await session.commit()
    return ImportSummary(
        account_id=account_id,
        account_name=account.name,
        inserted_count=len(plan.to_insert),
        skipped_count=len(plan.skipped),
    )


async def auto_label_imported_entries(
    session: AsyncSession, entries: list[LedgerEntry]
) -> None:
    """Assign the unique classification supported by historical payee consensus."""
    if not entries:
        return
    rows = await repo.list_labelled_payees(session)
    evidence = [
        LabelledPayee(entry_id=entry_id, payee=payee, label_id=tag_id)
        for entry_id, payee, tag_id in rows
    ]
    assignments = [
        (entry.id, tag_id)
        for entry in entries
        if entry.label_id is None
        and (tag_id := infer_label_id(entry.payee, evidence)) is not None
    ]
    if assignments:
        await repo.set_entry_label_assignments(session, assignments)


async def propose_links_for_entries(
    session: AsyncSession,
    account_id: int,
    entries: list[LedgerEntry],
) -> None:
    """Propose at most one auto link per entry and per target (#0041, #0440).

    Scores ``entries`` against the account's pending occurrences and its
    unreconciled manual entries, and gives each target to the highest-scoring
    entry (:func:`matching.assign`). An entry outside ``entries`` that holds an
    auto proposal on one of those occurrences competes too: if it loses, that
    link becomes ``superseded`` and it is proposed its next-best target; an entry
    in ``entries`` that loses one gets a ``superseded`` link to it. An
    occurrence the user proposed by hand is not offered, and a rejected pair is
    never proposed again. Prior auto proposals of ``entries`` are replaced, so
    re-running is idempotent; accepted and rejected history is never touched.
    """
    bill_candidates = await repo.list_match_candidates(session, account_id)
    manual_candidates = await repo.list_manual_match_candidates(session, account_id)
    batch = {entry.id: entry for entry in entries}
    for entry_id in batch:
        await repo.delete_auto_proposed_links(session, entry_id)
        await repo.delete_auto_proposed_entry_links(session, entry_id)
    links = await repo.list_occurrence_links(
        session, [c.occurrence_id for c in bill_candidates]
    )
    proposed = [link for link in links if link.status == LinkStatus.PROPOSED]
    chosen_by_hand = {
        link.occurrence_id for link in proposed if link.source == LinkSource.MANUAL
    }
    holders = {
        link.ledger_entry_id: link
        for link in proposed
        if link.source == LinkSource.AUTO and link.ledger_entry_id not in batch
    }
    rejected = frozenset(
        (link.ledger_entry_id, link.occurrence_id)
        for link in links
        if link.status == LinkStatus.REJECTED
    )
    contenders = dict(batch)
    if holders:
        contenders.update(await repo.get_ledger_entries(session, list(holders)))
    plan = matching.assign(
        [
            (
                entry_id,
                matching.MatchEntry(
                    account_id=entry.account_id,
                    payee=entry.payee,
                    amount=entry.amount,
                    entry_date=entry.date,
                ),
            )
            for entry_id, entry in sorted(contenders.items())
        ],
        [c for c in bill_candidates if c.occurrence_id not in chosen_by_hand],
        manual_candidates,
        clock.today(),
        rejected,
    )
    assigned = dict(plan.links)
    # A holder that keeps its occurrence keeps its link. One that loses it is
    # superseded before anything is written, so no occurrence has two proposals.
    for entry_id, link in holders.items():
        won = assigned.get(entry_id)
        if (
            won is not None
            and won.winner == "bill"
            and won.match.candidate.occurrence_id == link.occurrence_id
        ):
            del assigned[entry_id]
        else:
            link.status = LinkStatus.SUPERSEDED
    await session.flush()
    # An entry that lost an occurrence is recorded as superseded on it, so
    # Unmatch or a delete that reopens the occurrence offers it again.
    recorded = {
        (link.ledger_entry_id, link.occurrence_id)
        for link in links
        if link.status == LinkStatus.SUPERSEDED
    }
    for entry_id, occurrence_id in sorted(plan.lost - recorded):
        await repo.create_occurrence_link(
            session,
            ledger_entry_id=entry_id,
            occurrence_id=occurrence_id,
            source=LinkSource.AUTO.value,
            status=LinkStatus.SUPERSEDED.value,
        )
    for entry_id, won in sorted(assigned.items()):
        if won.winner == "bill":
            await repo.create_occurrence_link(
                session,
                ledger_entry_id=entry_id,
                occurrence_id=won.match.candidate.occurrence_id,
                source=LinkSource.AUTO.value,
                status=LinkStatus.PROPOSED.value,
            )
        else:
            await repo.create_entry_link(
                session,
                imported_entry_id=entry_id,
                manual_entry_id=won.match.candidate.occurrence_id,
                source=LinkSource.AUTO.value,
                status=LinkStatus.PROPOSED.value,
            )
    await session.flush()


# ---- import from Microsoft Money (Phase 4) -----------------------------------

# Preview metadata includes the uploaded name and normalized rows, never the
# file bytes or password. Consume only after a successful commit (#0459, #0460).
_MONEY_PARSE_CACHE: dict[
    str,
    (
        importmoney.MoneyParse
        | tuple[
            list[importmoney.MoneySeriesRow],
            list[importmoney.MoneyPosting],
            dict[str, str],
        ]
    ),
] = {}


class MoneyAlreadyImported(ValueError):
    """This database has already completed its single Money import."""

    code = "money_already_imported"

    def __init__(self) -> None:
        super().__init__(
            "This database already holds a Money import. To import again, start a new database."
        )


async def require_money_import_available(session: AsyncSession) -> None:
    if await repo.get_money_import_record(session) is not None:
        raise MoneyAlreadyImported()


async def money_import_status(session: AsyncSession) -> ImportMoneyStatus:
    record = await repo.get_money_import_record(session)
    if record is None:
        return ImportMoneyStatus(imported=False)
    return ImportMoneyStatus(
        imported=True,
        filename=record.filename,
        imported_at=record.imported_at.replace(tzinfo=UTC),
        summary=ImportMoneyCommitResponse.model_validate(record.summary)
        if record.summary
        else None,
    )


async def preview_money_import(
    session: AsyncSession, data: bytes, password: str, *, filename: str | None = None
) -> ImportMoneyParseResponse:
    """Parse an uploaded ``.mny`` (self-contained money parser) into a preview.

    The password reaches the JVM only via ``MNYPW`` inside
    :func:`app.importmoney.parse_money_all` and is never returned. For each
    distinct Money account the server resolves whether an existing same-named
    app account will be reused (``reused_account_id``) or a new one created
    (``None``) — the automatic mapping the commit will apply. The preview is
    where the whole posted register is surfaced (``register_count`` and
    per-account posting counts) so the user knows history will be imported.
    """
    await require_money_import_available(session)
    parsed = await asyncio.to_thread(importmoney.parse_money_all, data, password)
    await require_money_import_available(session)
    series, postings = parsed.series, parsed.postings
    label_defaults, label_conflicts = importmoney.native_label_plan(postings)
    parse_id = uuid.uuid4().hex
    _MONEY_PARSE_CACHE[parse_id] = replace(parsed, filename=filename)
    bill_count = sum(1 for r in series if r.kind == "bill")
    posting_counts = importmoney.build_posting_summaries(postings)
    accounts = []
    for summary in importmoney.build_account_summaries(series):
        existing = await repo.get_account_named(session, summary.name)
        accounts.append(
            ImportMoneyAccount(
                name=summary.name,
                bill_count=summary.bill_count,
                deposit_count=summary.deposit_count,
                posting_count=posting_counts.get(summary.name, 0),
                reused_account_id=existing.id if existing is not None else None,
            )
        )
    return ImportMoneyParseResponse(
        parse_id=parse_id,
        accounts=accounts,
        series=[
            ImportMoneySeries(
                kind=RecurringKind(r.kind),
                payee=r.payee,
                amount=r.amount,
                frequency=r.frequency,
                frequency_label=r.frequency_label,
                next_due=r.next_due,
                last_posted=r.last_posted,
                long_unpaid=r.long_unpaid,
                money_account=r.money_account,
            )
            for r in series
        ],
        bill_count=bill_count,
        deposit_count=len(series) - bill_count,
        register_count=len(postings),
        label_defaults=label_defaults,
        label_conflicts=label_conflicts,
        label_sources=sorted(
            {
                f"{dimension}:{name}"
                for posting in postings
                for dimension, name in posting.source_labels.items()
            }
        ),
    )


async def commit_money_import(
    session: AsyncSession,
    parse_id: str,
    *,
    label_mapping: dict[str, str | None] | None = None,
) -> ImportMoneyCommitResponse:
    """Write the entire Money import atomically and retain failed previews (#0459)."""
    try:
        cached = _MONEY_PARSE_CACHE.get(parse_id)
        record = await repo.claim_money_import(
            session,
            cached.filename if isinstance(cached, importmoney.MoneyParse) else None,
        )
        if record is None:
            raise MoneyAlreadyImported()
        result = await _prepare_money_import(
            session, parse_id, label_mapping=label_mapping
        )
        record.summary = result.model_dump(mode="json")
        await session.commit()
        _MONEY_PARSE_CACHE.pop(parse_id, None)
        return result
    except BaseException:
        await session.rollback()
        raise


async def _prepare_money_import(
    session: AsyncSession,
    parse_id: str,
    *,
    label_mapping: dict[str, str | None] | None = None,
) -> ImportMoneyCommitResponse:
    """Prepare accounts, schedules, labels and history for the single import."""
    cached = _MONEY_PARSE_CACHE.get(parse_id)
    if cached is None:
        raise LookupError("parse result not found — re-parse the .mny file first")
    if isinstance(cached, importmoney.MoneyParse):
        series = cached.series
        postings = cached.postings
        account_openings = cached.account_openings
    else:
        series, postings, account_openings = cached

    defaults, label_conflicts = importmoney.native_label_plan(postings)
    if label_conflicts and label_mapping is None:
        raise ValueError("resolve every ambiguous Money category in the label preview")
    if label_mapping is not None:
        sources = {
            f"{dimension}:{name}"
            for posting in postings
            for dimension, name in posting.source_labels.items()
        }
        if label_mapping.keys() - sources:
            raise ValueError("label mapping contains an unknown Money source")
        if any(
            name is not None and not name.strip() for name in label_mapping.values()
        ):
            raise ValueError("mapped label names must not be blank")

    effective_mapping = defaults if label_mapping is None else label_mapping

    # Resolve every distinct Money account (from both the schedule and the
    # register) to an app account, in the parser's stable first-seen order.
    # A Money account with only posted history and no live schedule still
    # resolves, since its postings must land somewhere.
    account_names: list[str] = []
    for s in importmoney.build_account_summaries(series):
        if s.name not in account_names:
            account_names.append(s.name)
    for name in importmoney.build_posting_summaries(postings):
        if name not in account_names:
            account_names.append(name)

    resolved: dict[str, tuple[Account, bool]] = {}
    for name in account_names:
        if name in resolved:
            continue
        existing = await repo.get_account_named(session, name)
        if existing is not None:
            resolved[name] = (existing, False)
            continue
        created = await repo.create_account(
            session,
            name=name,
            kind=importmoney.infer_account_kind(name),
            institution_name=None,
            opening_balance=to_decimal(account_openings.get(name, "0")),
        )
        resolved[name] = (created, True)

    # Reproduce the file's ending balances (issue #0019): anchor each resolved
    # Money account at its file opening balance (ACCT.amtOpen) so that
    # ``opening_balance + imported postings`` equals the file's ending balance.
    for name, (account, is_created) in resolved.items():
        if is_created:
            continue
        opening = to_decimal(account_openings.get(name, "0"))
        if account.opening_balance != opening:
            await repo.update_account(session, account, {"opening_balance": opening})

    created_by_account: dict[int, int] = {}
    created_total = 0
    for r in series:
        account, _is_created = resolved[r.money_account]
        payee = await ensure_payee(session, r.payee)
        await _prepare_recurring(
            session,
            kind=r.kind,
            payee_id=payee.id,
            account_id=account.id,
            amount=r.amount,
            frequency=r.frequency,
            next_date=r.next_due,
            remaining_count=None,
            memo=None,
        )
        created_by_account[account.id] = created_by_account.get(account.id, 0) + 1
        created_total += 1

    # The one-import contract removes deduplication against earlier imports.
    postings_by_account: dict[int, list[importmoney.MoneyPosting]] = {}
    for p in postings:
        account, _ = resolved[p.money_account]
        postings_by_account.setdefault(account.id, []).append(p)

    ledger_inserted_by_account: dict[int, int] = {}
    ledger_inserted_total = 0
    label_ids: dict[str, int] = {}
    import_batch = (
        await repo.create_import_batch(session, source="money")
        if postings_by_account
        else None
    )
    for account_id, fresh in postings_by_account.items():
        insert_rows = [
            (p.fitid, p.date, to_decimal(p.amount), p.payee, p.memo, p.check_num)
            for p in fresh
        ]
        if import_batch is None:  # pragma: no cover - guarded by fresh_by_account
            raise AssertionError("Money postings require an import batch")
        import_record = await repo.create_import(
            session,
            account_id=account_id,
            batch_id=import_batch.id,
            identifier_id=None,
            inserted_count=len(fresh),
            skipped_count=0,
        )
        entries = await repo.insert_money_entries(
            session, account_id, import_record.id, insert_rows
        )
        if effective_mapping:
            by_fitid = {posting.fitid: posting for posting in fresh}
            assignments: list[tuple[int, int]] = []
            for entry in entries:
                posting = by_fitid[entry.fitid or ""]
                for dimension in ("category", "classification1", "classification2"):
                    source_name = posting.source_labels.get(dimension)
                    if source_name is None:
                        continue
                    target = effective_mapping.get(f"{dimension}:{source_name}")
                    if target is not None:
                        target = target.strip()
                        if target not in label_ids:
                            label = await ensure_label(session, target)
                            label_ids[target] = label.id
                        assignments.append((entry.id, label_ids[target]))
                        break
            if assignments:
                await repo.set_entry_label_assignments(session, assignments)
        ledger_inserted_by_account[account_id] = len(fresh)
        ledger_inserted_total += len(fresh)

    return ImportMoneyCommitResponse(
        created_count=created_total,
        ledger_entries_inserted=ledger_inserted_total,
        accounts=[
            ImportMoneyCommitAccount(
                money_account=name,
                account_id=account.id,
                created=is_created,
                created_count=created_by_account.get(account.id, 0),
                ledger_inserted_count=ledger_inserted_by_account.get(account.id, 0),
            )
            for name, (account, is_created) in resolved.items()
        ],
    )


# ---- ledger mutations -------------------------------------------------------


def parse_ledger_amount(value: str) -> Decimal:
    """Coerce a scalar amount string to ``Decimal`` (never float)."""
    return to_decimal(value)


def apply_kind_sign(kind: EntryKind, amount: Decimal) -> Decimal:
    """Derive a row's stored sign from its kind (issue #0037).

    A Withdrawal is money out (negative), a Deposit money in (positive); the
    user enters an unsigned magnitude and the sign is applied here. Any other
    kind stores the amount verbatim (its sign is whatever the source carried).
    The magnitude is re-``abs``-ed so a stray sign on the input never slips
    through.
    """
    if kind is EntryKind.WITHDRAWAL:
        return -abs(amount)
    if kind is EntryKind.DEPOSIT:
        return abs(amount)
    return amount


async def create_ledger_entry(
    session: AsyncSession,
    account_id: int,
    edit: LedgerEdit,
    kind: EntryKind = EntryKind.MANUAL,
    to_account_id: int | None = None,
    label_id: int | None = None,
) -> LedgerEntry:
    """Create a ledger row, or a transfer's atomic double entry (issue #0037).

    For a transfer the From account is ``account_id`` and the money moves to
    ``to_account_id``; two linked rows are written in the same transaction so
    the pair lands together and nets to zero.
    """
    await _require_label(session, label_id)
    if kind is EntryKind.TRANSFER:
        if to_account_id is None:
            raise ValueError("a transfer requires a To account")
        return await _create_transfer(
            session, account_id, to_account_id, edit, label_id
        )
    entry = await repo.create_ledger_entry(
        session,
        account_id=account_id,
        entry_date=edit.entry_date,
        amount=apply_kind_sign(kind, edit.amount),
        payee=edit.payee,
        memo=edit.memo,
        check_num=edit.check_num,
        kind=kind,
    )
    entry.label_id = label_id
    await session.commit()
    return entry


async def _create_transfer(
    session: AsyncSession,
    from_account_id: int,
    to_account_id: int,
    edit: LedgerEdit,
    label_id: int | None = None,
) -> LedgerEntry:
    """Write the From/To pair of rows plus their link, atomically."""
    if to_account_id is None:
        raise ValueError("a transfer requires a To account")
    if to_account_id == from_account_id:
        raise ValueError("the transfer To account must differ from the From account")
    payee = (edit.payee or "Transfer").strip() or "Transfer"
    magnitude = abs(edit.amount)
    from_entry = await repo.create_ledger_entry(
        session,
        account_id=from_account_id,
        entry_date=edit.entry_date,
        amount=-magnitude,
        payee=payee,
        memo=edit.memo,
        check_num=None,
        kind=EntryKind.TRANSFER,
    )
    to_entry = await repo.create_ledger_entry(
        session,
        account_id=to_account_id,
        entry_date=edit.entry_date,
        amount=+magnitude,
        payee=payee,
        memo=edit.memo,
        check_num=None,
        kind=EntryKind.TRANSFER,
    )
    from_entry.label_id = label_id
    await repo.create_transfer(
        session, from_entry_id=from_entry.id, to_entry_id=to_entry.id
    )
    await session.commit()
    return from_entry


async def update_ledger_entry(
    session: AsyncSession, entry: LedgerEntry, edits: dict[str, Any]
) -> LedgerEntry:
    """Apply field updates; on first edit of an imported/money-imported row,
    snapshot originals (so the "edited since import" variant works for both)."""
    if "label_id" in edits:
        category_id = edits["label_id"]
        await _require_label(session, category_id)
        entry.label_id = category_id
    financial_edit = bool(
        set(edits)
        & {"date", "amount", "kind", "payee", "memo", "check_num", "to_account_id"}
    )
    if (
        financial_edit
        and entry.source in (EntrySource.IMPORTED, EntrySource.MONEY_IMPORTED)
        and not (await repo.get_override(session, entry.id))
    ):
        await repo.create_override(
            session,
            entry=entry,
            original_amount=entry.amount,
            original_date=entry.date,
            original_payee=entry.payee,
            original_memo=entry.memo,
            original_check_num=entry.check_num,
            original_fitid=entry.fitid,
        )
    # An edited transfer leg rebalances the whole pair (issue #0037).
    if edits.get("kind") == EntryKind.TRANSFER:
        return await _update_transfer(session, entry, edits)
    kind = edits.get("kind")
    if kind is not None and kind != EntryKind.MANUAL:
        entry.kind = kind
    if "amount" in edits:
        entry.amount = apply_kind_sign(
            entry.kind, parse_ledger_amount(str(edits["amount"]))
        )
    if edits.get("date") is not None:
        entry.date = edits["date"]
    if "payee" in edits and edits["payee"] is not None:
        entry.payee = str(edits["payee"])
    if "memo" in edits:
        entry.memo = None if edits["memo"] is None else str(edits["memo"])
    if "check_num" in edits:
        entry.check_num = (
            None if edits["check_num"] is None else str(edits["check_num"])
        )
    await session.flush()
    await session.commit()
    return entry


async def _update_transfer(
    session: AsyncSession, entry: LedgerEntry, edits: dict[str, Any]
) -> LedgerEntry:
    """Rebalance a transfer's double entry when either leg is edited.

    The pair keeps the same From/To accounts; amount/date/payee/memo are applied
    to both legs so the move stays symmetric and is never counted as income plus
    expense.
    """
    transfer = await repo.get_transfer_for_entry(session, entry.id)
    if transfer is None:
        raise ValueError("cannot edit a non-transfer row as a transfer")
    from_entry = await repo.get_ledger_entry(session, transfer.from_entry_id)
    to_entry = await repo.get_ledger_entry(session, transfer.to_entry_id)
    if from_entry is None or to_entry is None:
        raise ValueError("transfer is missing one of its legs")
    if "amount" in edits:
        magnitude = abs(parse_ledger_amount(str(edits["amount"])))
        from_entry.amount = -magnitude
        to_entry.amount = +magnitude
    if edits.get("date") is not None:
        from_entry.date = to_entry.date = edits["date"]
    if "payee" in edits and edits["payee"] is not None:
        from_entry.payee = to_entry.payee = str(edits["payee"])
    if "memo" in edits:
        from_entry.memo = to_entry.memo = (
            None if edits["memo"] is None else str(edits["memo"])
        )
    if "check_num" in edits:
        entry.check_num = (
            None if edits["check_num"] is None else str(edits["check_num"])
        )
    await session.flush()
    await session.commit()
    return entry


async def ledger_deletion_entries(
    session: AsyncSession, entry: LedgerEntry
) -> list[LedgerEntry]:
    """Return the ledger rows removed by a delete, in execution order."""
    doomed = [entry]
    if entry.kind == EntryKind.TRANSFER:
        transfer = await repo.get_transfer_for_entry(session, entry.id)
        if transfer is not None:
            mate_id = (
                transfer.to_entry_id
                if transfer.from_entry_id == entry.id
                else transfer.from_entry_id
            )
            mate = await repo.get_ledger_entry(session, mate_id)
            if mate is not None:
                doomed.append(mate)
    return doomed


async def delete_ledger_entry(session: AsyncSession, entry: LedgerEntry) -> None:
    """Delete a ledger row — both legs when it is one half of a transfer.

    A transfer's two legs (and their link) must go together: deleting one side
    and leaving the other would orphan the remaining leg and unbalance the move.
    The ``transfers`` link row is removed by ON DELETE CASCADE when its legs go.

    A row that is an occurrence's recorded payment releases it first, so no
    occurrence is left ``entered`` with nothing behind it (#0428): the series'
    latest is reopened as Unmatch would, an older one is marked skipped.
    """
    doomed = await ledger_deletion_entries(session, entry)
    released = [await _undo_accept(session, row, older="skip") for row in doomed]
    for row in doomed:
        await repo.delete_ledger_entry(session, row)
    await session.flush()
    gone = {row.id for row in doomed}
    for account_id, entry_ids in released:
        await _repropose(session, account_id, [i for i in entry_ids if i not in gone])
    await session.commit()


def build_edit(
    date_val: date, amount: str, payee: str, memo: str | None, check_num: str | None
) -> LedgerEdit:
    """Assemble a validated :class:`LedgerEdit` for creation."""
    return LedgerEdit(
        entry_date=date_val,
        amount=parse_ledger_amount(amount),
        payee=payee,
        memo=memo,
        check_num=check_num,
    )


# ---- payees / labels --------------------------------------------------------


async def ensure_payee(session: AsyncSession, name: str) -> Payee:
    """Find-or-create a payee, deduping case-insensitively."""
    existing = await repo.get_payee_named(session, name)
    if existing is not None:
        return existing
    return await repo.create_payee(session, name)


async def ensure_label(session: AsyncSession, name: str) -> Label:
    """Find-or-create a label, deduping case-insensitively."""
    existing = await repo.get_label_named(session, name)
    if existing is not None:
        return existing
    # No explicit color on the inline find-or-create path: the repository
    # auto-assigns ``LABEL_PALETTE[id % len]`` so every label has a color.
    return await repo.create_label(session, name, color=None)


def label_out(label: Label | None) -> LabelOut | None:
    """The API shape of an entry's or series' one label, if it has one."""
    if label is None:
        return None
    return LabelOut(
        id=label.id,
        name=label.name,
        color=label.color,
        spending_visible=label.spending_visible,
    )


# ---- recurring --------------------------------------------------------------


# The account kinds a recurring series may target. Stated as an allowlist rather
# than "not credit" so a newly added debt kind (the HELOC, feature #0175) is
# excluded by default instead of silently becoming schedulable.
BANK_ACCOUNT_KINDS = frozenset({AccountKind.CHECKING, AccountKind.SAVINGS})


def is_bank_account(account: Account) -> bool:
    """Whether *account* is a checking/savings account (pure)."""
    kind = (
        account.kind
        if isinstance(account.kind, AccountKind)
        else AccountKind(account.kind)
    )
    return kind in BANK_ACCOUNT_KINDS


def _require_bank_account(account: Account) -> None:
    """A recurring series must target a bank (checking/savings) account.

    Enforced here (and reused by the router) so a series can never be pointed
    at a credit card or a HELOC — a schedule only makes sense against money you
    spend or receive in a bank account.
    """
    if not is_bank_account(account):
        raise ValueError("a recurring series must target a bank account")


async def create_recurring(
    session: AsyncSession,
    *,
    kind: str,
    payee_id: int | None = None,
    account_id: int,
    amount: str,
    frequency: str,
    next_date: date,
    remaining_count: int | None,
    memo: str | None,
    label_id: int | None = None,
    budget_only: bool = False,
    to_account_id: int | None = None,
) -> RecurringItem:
    """Create a series and commit it for ordinary callers."""
    item = await _prepare_recurring(
        session,
        kind=kind,
        payee_id=payee_id,
        account_id=account_id,
        amount=amount,
        frequency=frequency,
        next_date=next_date,
        remaining_count=remaining_count,
        memo=memo,
        label_id=label_id,
        budget_only=budget_only,
        to_account_id=to_account_id,
    )
    await session.commit()
    return item


async def _prepare_recurring(
    session: AsyncSession,
    *,
    kind: str,
    payee_id: int | None = None,
    account_id: int,
    amount: str,
    frequency: str,
    next_date: date,
    remaining_count: int | None,
    memo: str | None,
    label_id: int | None = None,
    budget_only: bool = False,
    to_account_id: int | None = None,
) -> RecurringItem:
    """Create a series and its current (seq 0) occurrence.

    The current occurrence is materialized immediately so the grid has
    something to show; future occurrences are refilled lazily on advance.
    """
    # Reject an unknown frequency at the service boundary (pure lookup).
    _require_budget_only_bill(RecurringKind(kind), budget_only)
    cadence_pair(frequency)
    amt = to_decimal(amount)
    if amt <= 0:
        raise ValueError("amount must be positive")

    account = await repo.get_account(session, account_id)
    if account is None:
        raise LookupError(f"account {account_id} does not exist")
    _require_bank_account(account)
    if to_account_id is not None:
        payee_id = None
    elif await repo.get_payee(session, payee_id) is None:
        raise LookupError(f"payee {payee_id} does not exist")

    await validate_recurring_transfer(
        session, account_id, to_account_id, kind, budget_only
    )
    await _require_label(session, label_id)

    item = await repo.create_recurring(
        session,
        kind=kind,
        payee_id=payee_id,
        account_id=account_id,
        amount=amt,
        frequency=frequency,
        next_date=next_date,
        remaining_count=remaining_count,
        memo=memo,
        budget_only=budget_only,
        to_account_id=to_account_id,
    )
    item.label_id = label_id
    await repo.create_occurrence(session, item_id=item.id, seq=0, due_date=next_date)
    await dismiss_elapsed(session, clock.today(), [item])
    return item


async def validate_recurring_transfer(
    session: AsyncSession,
    account_id: int,
    to_account_id: int | None,
    kind: str,
    budget_only: bool,
) -> None:
    """A transfer is an ordinary outgoing schedule with an explicit bank destination."""
    if to_account_id is None:
        return
    if kind != "bill" or budget_only:
        raise ValueError("a recurring transfer must be a non-Budget-Only bill")
    if account_id == to_account_id:
        raise ValueError("transfer destination must differ from the source account")
    destination = await repo.get_account(session, to_account_id)
    if destination is None:
        raise LookupError("transfer destination account does not exist")
    _require_bank_account(destination)


def _require_budget_only_bill(kind: RecurringKind, budget_only: bool) -> None:
    if budget_only and kind != RecurringKind.BILL:
        raise ValueError("only a bill can be Budget Only")


async def dismiss_elapsed(
    session: AsyncSession, asof: date, items: list[RecurringItem] | None = None
) -> int:
    """Persist elapsed allowances without payments; caller owns commit (#0380)."""
    if items is None:
        items = await repo.list_recurring(session)
    dismissed = 0
    for item in items:
        if not (item.active and item.budget_only):
            continue
        pending = await repo.get_pending_occurrence(session, item.id)
        while (
            pending is not None
            and pending.due_date < asof
            and item.remaining_count != 0
        ):
            await _resolve_occurrence(
                session, item, pending, OccurrenceStatus.DISMISSED
            )
            await session.flush()
            await _advance_series(session, item, pending)
            dismissed += 1
            pending = await repo.get_pending_occurrence(session, item.id)
        await discard_stranded_overrides(session, item)
    return dismissed


async def _require_label(session: AsyncSession, label_id: int | None) -> None:
    """Reject an unknown label before writing any classification."""
    if label_id is not None and await repo.get_label(session, label_id) is None:
        raise LookupError(f"label {label_id} does not exist")


async def update_recurring(
    session: AsyncSession, item: RecurringItem, edits: dict[str, Any]
) -> RecurringItem:
    """Apply field edits to a series (any phase is welcome to add more).

    The series plus its current **pending** occurrence stay in sync; historical
    (entered/skipped) occurrences and ledger link history are never rewritten
    (AC.1.6). Occurrence overrides survive every edit except a schedule change
    that strands them — a new next date, frequency or remaining count — or a
    deactivation (#0318).
    """
    destination_id = edits.get("to_account_id", item.to_account_id)
    if destination_id is None and edits.get("payee_id", item.payee_id) is None:
        raise ValueError("a bill or deposit requires a payee")
    await validate_recurring_transfer(
        session,
        edits.get("account_id") or item.account_id,
        edits.get("to_account_id", item.to_account_id),
        str(edits.get("kind") or item.kind),
        bool(edits["budget_only"])
        if edits.get("budget_only") is not None
        else bool(item.budget_only),
    )
    _require_budget_only_bill(
        RecurringKind(edits.get("kind") or item.kind),
        bool(edits["budget_only"])
        if edits.get("budget_only") is not None
        else bool(item.budget_only),
    )
    await dismiss_elapsed(session, clock.today(), [item])
    if "label_id" in edits:
        category_id = edits["label_id"]
        await _require_label(session, category_id)
        item.label_id = category_id
    if edits.get("frequency") is not None:
        cadence_pair(str(edits["frequency"]))
        item.frequency = str(edits["frequency"])
    if edits.get("payee_id") is not None:
        if await repo.get_payee(session, int(edits["payee_id"])) is None:
            raise LookupError("payee does not exist")
        item.payee_id = int(edits["payee_id"])
    if edits.get("account_id") is not None:
        new_account = await repo.get_account(session, int(edits["account_id"]))
        if new_account is None:
            raise LookupError("account does not exist")
        _require_bank_account(new_account)
    if edits.get("memo") is not None:
        item.memo = str(edits["memo"])
    if edits.get("next_date") is not None and edits["next_date"] != item.next_date:
        item.next_date = edits["next_date"]
        item.anchor_day = item.next_date.day
    if "remaining_count" in edits:
        item.remaining_count = edits["remaining_count"]
    if edits.get("active") is not None:
        item.active = bool(edits["active"])

    # Keep the current pending occurrence aligned with the series' schedule.
    pending = await repo.get_pending_occurrence(session, item.id)
    if pending is not None and edits.get("next_date") is not None:
        pending.due_date = edits["next_date"]

    if edits.get("amount") is not None:
        amt = to_decimal(edits["amount"])
        if amt <= 0:
            raise ValueError("amount must be positive")
        item.amount = amt

    # A present ``label_id`` sets the series' label; ``None`` clears it. It
    # never touches entered/skipped occurrences or their ledger rows (AC.1.6).
    if "label_id" in edits:
        label_id = edits["label_id"]
        await _require_label(session, label_id)
        item.label_id = label_id

    if destination_id is not None:
        item.payee_id = None
    # Apply the validated relationship together before any flush (#0387).
    if edits.get("budget_only") is not None:
        item.budget_only = bool(edits["budget_only"])
    if edits.get("kind") is not None:
        item.kind = RecurringKind(edits["kind"])
    if edits.get("account_id") is not None:
        item.account_id = int(edits["account_id"])
    if "to_account_id" in edits:
        item.to_account_id = edits["to_account_id"]
    await dismiss_elapsed(session, clock.today(), [item])
    await discard_stranded_overrides(session, item)
    await session.commit()
    return item


async def delete_recurring(session: AsyncSession, item: RecurringItem) -> None:
    """Deactivate a series and remove its overrides; history is retained."""
    await repo.soft_delete_recurring(session, item)
    await repo.delete_overrides(session, item.id)
    await session.commit()


async def discard_stranded_overrides(
    session: AsyncSession, item: RecurringItem
) -> dict[date, Decimal]:
    """Delete the overrides that no longer land on the series' schedule.

    The schedule is the pending occurrence's date stepped by the frequency, up to
    ``remaining_count`` occurrences; an inactive series projects nothing. Returns
    the discarded ``{due_date: amount}``.
    """
    overrides = await repo.list_overrides(session, item.id)
    if not overrides:
        return {}
    pending = await repo.get_pending_occurrence(session, item.id)
    seed = pending.due_date if pending is not None and item.active else None
    keep = surviving_override_dates(
        (o.due_date for o in overrides),
        seed,
        item.frequency,
        item.remaining_count,
        item.anchor_day,
    )
    stranded = {o.due_date: o.amount for o in overrides if o.due_date not in keep}
    await repo.delete_overrides(session, item.id, list(stranded))
    return stranded


# How many upcoming occurrences the occurrences dialog lists, and so how far
# ahead an override may be set (#0319).
OCCURRENCE_HORIZON = 24


async def upcoming_occurrence_dates(
    session: AsyncSession, item: RecurringItem, count: int = OCCURRENCE_HORIZON
) -> list[date]:
    """The next ``count`` due dates from the pending occurrence.

    A finite series lists only what it has left, and an inactive or finished one
    lists nothing — the dates the forecast projects (#0324).
    """
    pending = await repo.get_pending_occurrence(session, item.id)
    if pending is None or not item.active:
        return []
    seed: date | None = pending.due_date
    remaining = item.remaining_count
    if item.budget_only:
        seed, remaining = pending_after_elapsed(
            seed, item.frequency, remaining, clock.today(), item.anchor_day
        )
    if seed is None:
        return []
    limit = count if remaining is None else min(count, remaining)
    return occurrence_dates(
        seed, item.frequency, limit=limit, anchor_day=item.anchor_day
    )


async def list_upcoming_occurrences(
    session: AsyncSession, item: RecurringItem, count: int = OCCURRENCE_HORIZON
) -> RecurringOccurrencesOut:
    """A series' next occurrences with their effective amounts."""
    dates = await upcoming_occurrence_dates(session, item, count)
    overrides = (await repo.override_amounts(session, [item.id])).get(item.id, {})
    return RecurringOccurrencesOut(
        item_id=item.id,
        series_amount=str(item.amount),
        occurrences=[
            RecurringOccurrenceOut(
                due_date=due,
                amount=str(effective_amount(item.amount, overrides, due)),
                overridden=due in overrides,
                pending=index == 0,
            )
            for index, due in enumerate(dates)
        ],
    )


def parse_override_amount(value: str) -> Decimal:
    """A positive money amount with at most two decimal places."""
    amount = to_decimal(value)
    if not amount.is_finite() or amount <= 0:
        raise ValueError("an occurrence amount must be positive")
    if amount != round_money(amount):
        raise ValueError("an occurrence amount has at most two decimal places")
    return round_money(amount)


async def validate_occurrence_edits(
    session: AsyncSession,
    item: RecurringItem,
    edits: list[tuple[date, str | None]],
) -> list[tuple[date, Decimal | None]]:
    """Check a batch of occurrence amount edits; ``None`` means "clear".

    Each date must be one of the next :data:`OCCURRENCE_HORIZON` occurrences and
    appear once; each amount is positive with at most two places. An amount
    equal to the series amount is returned as ``None`` so an override never
    restates the series. Raises ``ValueError`` on the first problem.
    """
    if not edits:
        raise ValueError("at least one occurrence amount is required")
    allowed = set(await upcoming_occurrence_dates(session, item))
    seen: set[date] = set()
    parsed: list[tuple[date, Decimal | None]] = []
    for due, raw in edits:
        if due not in allowed:
            raise ValueError(
                f"{due.isoformat()} is not one of the series' next "
                f"{OCCURRENCE_HORIZON} occurrences"
            )
        if due in seen:
            raise ValueError(f"{due.isoformat()} is edited more than once")
        seen.add(due)
        amount = None if raw is None else parse_override_amount(raw)
        parsed.append((due, None if amount == item.amount else amount))
    return parsed


async def set_occurrence_amounts(
    session: AsyncSession,
    item: RecurringItem,
    edits: list[tuple[date, str | None]],
) -> list[tuple[date, Decimal | None]]:
    """Apply a batch of occurrence amount edits, all or nothing.

    Validates the whole batch before writing any of it, and commits once.
    Returns the applied edits (``None`` = override cleared).
    """
    parsed = await validate_occurrence_edits(session, item, edits)
    await repo.delete_overrides(
        session, item.id, [due for due, amount in parsed if amount is None]
    )
    for due, amount in parsed:
        if amount is not None:
            await repo.set_override(session, item.id, due, amount)
    await session.commit()
    return parsed


async def override_impact(
    session: AsyncSession,
    item: RecurringItem,
    *,
    next_date: date,
    frequency: str,
    remaining_count: int | None,
) -> list[date]:
    """The override dates a proposed schedule would discard, without saving it."""
    cadence_pair(frequency)
    overrides = await repo.list_overrides(session, item.id)
    keep = surviving_override_dates(
        (o.due_date for o in overrides),
        next_date,
        frequency,
        remaining_count,
        item.anchor_day if next_date == item.next_date else next_date.day,
    )
    return [o.due_date for o in overrides if o.due_date not in keep]


async def _resolve_occurrence(
    session: AsyncSession,
    item: RecurringItem,
    occurrence: RecurringOccurrence,
    status: OccurrenceStatus,
) -> None:
    """Enter or skip a pending occurrence, recording the amount it was due at.

    Its override, if any, moves into ``scheduled_amount``, so the amount has one
    writable location before and after (#0318).
    """
    override = await repo.get_occurrence_override(session, item.id, occurrence.due_date)
    occurrence.scheduled_amount = occurrence_amount(
        None, item.amount, override.amount if override is not None else None
    )
    occurrence.status = status
    if override is not None:
        await repo.delete_overrides(session, item.id, [occurrence.due_date])


async def preview_skip(
    session: AsyncSession, item: RecurringItem, mode: str, asof: date
) -> list[date]:
    """Due dates :func:`skip_recurring` would resolve, without writing (#0451).

    Mirrors its loop: ``overdue`` keeps advancing past every occurrence it would
    materialize while that one is still due before ``asof``.
    """
    pending = [
        (o.due_date, o.seq)
        for o in await repo.list_pending_occurrences(session, item.id)
    ]
    remaining_count = item.remaining_count
    anchor_day = item.anchor_day
    # Budget Only catch-up resolves elapsed allowances before the skip loop.
    while (
        item.active
        and item.budget_only
        and pending
        and pending[0][0] < asof
        and remaining_count != 0
    ):
        due, seq = pending.pop(0)
        if anchor_day is None:
            anchor_day = due.day
        if remaining_count is not None:
            remaining_count = max(remaining_count - 1, 0)
        if not pending and remaining_count != 0:
            nxt = advance(due, seq, item.frequency, anchor_day)
            if nxt is not None:
                pending.append(nxt)
    if mode == "earliest":
        return [due for due, _seq in pending[:1]]
    skipped: list[date] = []
    while True:
        targets = [(due, seq) for due, seq in pending if due < asof]
        if not targets:
            return skipped
        if anchor_day is None:
            anchor_day = targets[0][0].day
        skipped.extend(due for due, _seq in targets)
        if remaining_count is not None:
            remaining_count = max(remaining_count - len(targets), 0)
        if len(targets) < len(pending) or remaining_count == 0:
            return skipped
        last_due, last_seq = targets[-1]
        nxt = advance(last_due, last_seq, item.frequency, anchor_day)
        if nxt is None:
            return skipped
        pending = [nxt]


async def skip_recurring(
    session: AsyncSession, item: RecurringItem, mode: str, asof: date
) -> RecurringItem:
    """Mark unrecorded occurrence(s) skipped and advance the series' pointer.

    ``earliest`` marks just the current (earliest pending) occurrence skipped;
    ``overdue`` marks every pending occurrence due before ``asof`` skipped. After
    skipping, the series advances to its next occurrence — materializing it if
    none remains pending. Skipped occurrences stay on record (soft skip), so the
    grid moves on without deleting history.
    """
    await dismiss_elapsed(session, asof, [item])
    while True:
        pending = await repo.list_pending_occurrences(session, item.id)
        if mode == "earliest":
            targets = pending[:1]
        else:
            targets = [o for o in pending if o.due_date < asof]
        if not targets:
            break
        if targets and item.anchor_day is None:
            item.anchor_day = targets[0].due_date.day
        for occ in targets:
            await _resolve_occurrence(session, item, occ, OccurrenceStatus.SKIPPED)
        await session.flush()

        if targets:
            if item.remaining_count is not None:
                item.remaining_count = max(item.remaining_count - len(targets), 0)
            # The pointer moves to the earliest still-pending occurrence; if every
            # pending one was just skipped (or there was nothing left), materialize
            # the next one by advancing from the last skipped due date.
            skipped_ids = {o.id for o in targets}
            remaining = [o for o in pending if o.id not in skipped_ids]
            if remaining:
                item.next_date = remaining[0].due_date
            elif item.remaining_count != 0:
                last = targets[-1]
                nxt = advance(last.due_date, last.seq, item.frequency, item.anchor_day)
                if nxt is not None:
                    next_date, next_seq = nxt
                    await repo.create_occurrence(
                        session, item_id=item.id, seq=next_seq, due_date=next_date
                    )
                    item.next_date = next_date
            await discard_stranded_overrides(session, item)
        if mode == "earliest":
            break
    await session.commit()
    return item


async def enter_recurring(
    session: AsyncSession,
    item: RecurringItem,
    *,
    account_id: int,
    entry_date: date,
    amount: str,
    payee_id: int | None = None,
    memo: str | None,
    check_num: str | None,
    label_id: int | None | Literal["series"] = "series",
) -> RecurringItem:
    """Turn the current (earliest pending) occurrence into a ledger entry.

    Phase 3 "Record Payment": creates one ``manual`` ledger row with the
    entered values (the amount is signed by kind — bills negative, deposits
    positive), marks the current occurrence ``entered`` and points it at the
    new row, records an ``accepted`` ``manual`` link, labels the row, and
    advances the series: ``remaining_count`` decrements (when set) and the
    next occurrence is materialized from the cadence unless the series just
    ended. Per-occurrence overrides (account/date/amount/label) touch only this
    ledger row and the current occurrence, never the series' schedule. The row
    takes the series' label unless ``label_id`` names another or ``None``.
    """
    if item.budget_only:
        raise ValueError("Budget Only bills cannot be entered or reconciled")
    pending = await repo.get_pending_occurrence(session, item.id)
    if pending is None:
        raise ValueError("no pending occurrence to enter")

    account = await repo.get_account(session, account_id)
    if account is None:
        raise LookupError(f"account {account_id} does not exist")
    _require_bank_account(account)
    payee = await repo.get_payee(session, payee_id)
    if payee is None and item.to_account_id is None:
        raise LookupError(f"payee {payee_id} does not exist")

    amt = to_decimal(amount)
    if amt <= 0:
        raise ValueError("amount must be positive")
    if label_id == "series":
        label_id = item.label_id
    await _require_label(session, label_id)

    await validate_recurring_transfer(
        session, account_id, item.to_account_id, str(item.kind), bool(item.budget_only)
    )
    signed = -amt if item.kind == RecurringKind.BILL else amt
    entry = await repo.create_ledger_entry(
        session,
        account_id=account_id,
        entry_date=entry_date,
        amount=signed,
        payee=payee.name
        if payee is not None and item.to_account_id is None
        else "Transfer",
        memo=memo,
        check_num=check_num,
    )
    if item.to_account_id is not None:
        entry.kind = EntryKind.TRANSFER
        receiving = await repo.create_ledger_entry(
            session,
            account_id=item.to_account_id,
            entry_date=entry_date,
            amount=amt,
            payee=payee.name
            if payee is not None and item.to_account_id is None
            else "Transfer",
            memo=memo,
            check_num=None,
            kind=EntryKind.TRANSFER,
        )
        await repo.create_transfer(
            session, from_entry_id=entry.id, to_entry_id=receiving.id
        )
    entry.label_id = label_id

    await _resolve_occurrence(session, item, pending, OccurrenceStatus.ENTERED)
    pending.ledger_entry_id = entry.id
    await repo.create_occurrence_link(
        session,
        ledger_entry_id=entry.id,
        occurrence_id=pending.id,
        source=LinkSource.MANUAL.value,
        status=LinkStatus.ACCEPTED.value,
    )

    await _advance_series(session, item, pending)
    await session.commit()
    return item


async def _advance_series(
    session: AsyncSession, item: RecurringItem, entered: RecurringOccurrence
) -> None:
    """Advance a series pointer after one occurrence is entered.

    Consumes one remaining count (when set) and steps the pointer to the next
    occurrence, materializing it from the cadence unless the series ended. A
    one-time series (advance -> None) or a just-finished finite series does not
    materialize a successor. Shared by the Enter-in-ledger flow (Phase 3) and
    reconciliation Accept (Phase 6).
    """
    if item.anchor_day is None:
        item.anchor_day = entered.due_date.day
    if item.remaining_count is not None:
        item.remaining_count = max(item.remaining_count - 1, 0)
        ended = item.remaining_count == 0
    else:
        ended = False
    pending = (
        await repo.get_pending_occurrence(session, item.id)
        if item.budget_only
        else None
    )
    if not ended and pending is not None:
        item.next_date = pending.due_date
    elif not ended:
        nxt = advance(entered.due_date, entered.seq, item.frequency, item.anchor_day)
        if nxt is not None:
            next_date, next_seq = nxt
            await repo.create_occurrence(
                session, item_id=item.id, seq=next_seq, due_date=next_date
            )
            item.next_date = next_date
    await session.flush()


def compose_series(
    item: RecurringItem,
    payee_name: str,
    account_name: str | None,
    occurrence: RecurringOccurrence | None,
    asof: date,
    label: Label | None = None,
    last_posted: date | None = None,
    overrides: Mapping[date, Decimal] | None = None,
) -> RecurringGridRow:
    """Assemble one grid row from a series and its current occurrence.

    Pure orchestration: derives the frequency label, overdue days, and liveness
    from the pure cadence/recurring modules. ``occurrence`` is the series'
    current (earliest pending) occurrence, if any. ``label`` is the series' single
    classification, rendered into the row as ``LabelOut``. ``overrides`` are
    the series' per-occurrence amounts; ``scheduled_amount`` is the current
    occurrence's effective amount (#0318).
    """
    frequency_label, period_days = cadence_pair(item.frequency)
    next_date = item.next_date
    due_date = occurrence.due_date if occurrence is not None else None
    occ_status = occurrence.status.value if occurrence is not None else None
    remaining = item.remaining_count
    if item.active and item.budget_only:
        due_date, remaining = pending_after_elapsed(
            due_date, item.frequency, remaining, asof, item.anchor_day
        )
        next_date = due_date or next_date
        occ_status = "pending" if due_date is not None else None
    override = (overrides or {}).get(due_date) if due_date is not None else None
    scheduled = (
        str(
            occurrence_amount(
                occurrence.scheduled_amount if occurrence is not None else None,
                item.amount,
                override,
            )
        )
        if due_date is not None
        else None
    )
    overdue = overdue_days(asof, due_date) if due_date is not None else 0
    liveness_status = cadence_mod.liveness(asof, None, due_date, None, period_days)
    return RecurringGridRow(
        id=item.id,
        label_id=item.label_id,
        kind=item.kind.value,
        budget_only=bool(item.budget_only),
        payee=payee_name,
        payee_id=item.payee_id,
        account_id=item.account_id,
        to_account_id=item.to_account_id,
        account_name=account_name,
        amount=str(item.amount),
        frequency=item.frequency,
        frequency_label=frequency_label,
        next_date=next_date,
        anchor_day=item.anchor_day,
        remaining_count=remaining,
        memo=item.memo,
        active=item.active,
        label=label_out(label),
        due_date=due_date,
        occurrence_status=occ_status,
        scheduled_amount=scheduled,
        amount_overridden=override is not None,
        overdue_days=overdue,
        last_posted=last_posted,
        liveness=liveness_status,
    )


# ---- reconciliation (Phase 6) ------------------------------------------------


def _reconciliation_out(
    link: LedgerOccurrenceLink,
    occurrence: RecurringOccurrence,
    item: RecurringItem,
    payee: Payee | None,
    override: Decimal | None = None,
) -> ReconciliationOut:
    """Assemble the Phase 6 super-row payload for a ledger entry's active link.

    ``scheduled_amount`` is what a recorded occurrence was due at, or a pending
    occurrence's effective amount (#0318).
    """
    return ReconciliationOut(
        link_id=link.id,
        status=link.status.value,
        source=link.source.value,
        occurrence_id=occurrence.id,
        due_date=occurrence.due_date,
        scheduled_amount=str(
            occurrence_amount(occurrence.scheduled_amount, item.amount, override)
        ),
        item_id=item.id,
        series_payee=payee.name if payee is not None else "Transfer",
        kind=item.kind.value,
    )


async def reconciliation_for_entry(
    session: AsyncSession, entry: LedgerEntry
) -> ReconciliationOut | None:
    """The entry's active reconciliation (proposed or accepted), or ``None``."""
    ctx = await repo.get_current_reconciliation(session, entry.id)
    if ctx is None:
        return None
    link, occurrence, item, payee = ctx
    overrides = await repo.override_amounts(session, [item.id])
    return _reconciliation_out(
        link,
        occurrence,
        item,
        payee,
        overrides.get(item.id, {}).get(occurrence.due_date),
    )


async def reconciliations_for_entries(
    session: AsyncSession, entry_ids: list[int]
) -> dict[int, ReconciliationOut]:
    """Active reconciliation payloads for many entries in ONE query (batching).

    Replaces the per-entry ``reconciliation_for_entry`` N+1 in the register page
    path. Returns ``{entry_id: ReconciliationOut}``; entries with no active link
    are absent.
    """
    contexts = await repo.get_current_reconciliations(session, entry_ids)
    overrides = await repo.override_amounts(
        session, sorted({ctx[2].id for ctx in contexts.values()})
    )
    out: dict[int, ReconciliationOut] = {}
    for entry_id, (link, occurrence, item, payee) in contexts.items():
        out[entry_id] = _reconciliation_out(
            link,
            occurrence,
            item,
            payee,
            overrides.get(item.id, {}).get(occurrence.due_date),
        )
    return out


async def _validate_recurring_transfer_entry(
    session: AsyncSession,
    item: RecurringItem,
    entry: LedgerEntry,
) -> None:
    """Only reconcile an existing complete transfer to its source occurrence."""
    if item.to_account_id is None:
        return
    transfer = await repo.get_transfer_for_entry(session, entry.id)
    if (
        transfer is None
        or transfer.from_entry_id != entry.id
        or entry.account_id != item.account_id
    ):
        raise ValueError("match a linked transfer from the scheduled source account")
    legs = await repo.get_ledger_entries(session, [transfer.to_entry_id])
    receiving = legs[transfer.to_entry_id]
    if (
        receiving.account_id != item.to_account_id
        or receiving.amount != -entry.amount
        or receiving.date != entry.date
    ):
        raise ValueError(
            "transfer must match the scheduled destination and have balanced same-day legs"
        )


async def accept_occurrence_link(
    session: AsyncSession, entry: LedgerEntry
) -> LedgerEntry:
    """Accept the entry's current **proposed** link (phase 6 Accept).

    The occurrence is marked ``entered`` and pointed at the entry, the link
    becomes ``accepted``, and the series advances to its next occurrence — all
    without touching the ledger entry, so the **bank's values always win**. The
    entry is returned unchanged (its reconciliation now reads ``accepted``).
    """
    ctx = await repo.get_current_reconciliation(session, entry.id)
    if ctx is None:
        raise ValueError("no reconciliation link to accept")
    link, occurrence, item, _payee = ctx
    await _validate_recurring_transfer_entry(session, item, entry)
    if item.budget_only:
        raise ValueError("Budget Only bills cannot be entered or reconciled")
    if link.status != LinkStatus.PROPOSED:
        raise ValueError("only a proposed link can be accepted")
    if occurrence.status != OccurrenceStatus.PENDING:
        raise ValueError("that occurrence is already recorded")
    await _resolve_occurrence(session, item, occurrence, OccurrenceStatus.ENTERED)
    occurrence.ledger_entry_id = entry.id
    # The only proposal on this occurrence, so no other row is stranded (#0440).
    link.status = LinkStatus.ACCEPTED
    # A series' label classifies the transaction its occurrence represents; it
    # labels the bank row only when the row has no label of its own (#0304).
    if entry.label_id is None and item.label_id is not None:
        await repo.set_entry_label(session, entry.id, item.label_id)
    await _advance_series(session, item, occurrence)
    await session.commit()
    return entry


async def reject_occurrence_link(
    session: AsyncSession, entry: LedgerEntry
) -> LedgerEntry:
    """Reject the entry's current proposed/manual link (reconciliation "Don't
    match"): mark it ``rejected`` so the ledger row returns to normal. Accepted
    links are never rejected. The entry is never modified.
    """
    ctx = await repo.get_current_reconciliation(session, entry.id)
    if ctx is None:
        raise ValueError("no reconciliation link to reject")
    link = ctx[0]
    if link.status != LinkStatus.PROPOSED:
        raise ValueError("only a proposed link can be rejected")
    link.status = LinkStatus.REJECTED
    await session.commit()
    return entry


async def unmatch_occurrence_link(
    session: AsyncSession, entry: LedgerEntry
) -> LedgerEntry:
    """Undo the entry's **accepted** link (reconciliation "Unmatch", #0428).

    The inverse of :func:`accept_occurrence_link`: the occurrence is pending
    again at the amount it was due at, the series is back where it was before
    the accept, and the link is ``rejected`` so the row stays unmatched until
    it is matched again. Only a series' latest recorded occurrence can be
    reopened; an older one is refused, since later payments sit on top of it.
    The entry is never modified, its label included.
    """
    if not await repo.list_accepted_occurrence_links(session, entry.id):
        raise ValueError("no accepted match to undo")
    account_id, entry_ids = await _undo_accept(session, entry, older="refuse")
    await _repropose(session, account_id, entry_ids)
    await session.commit()
    return entry


async def _undo_accept(
    session: AsyncSession,
    entry: LedgerEntry,
    *,
    older: Literal["refuse", "skip"],
) -> tuple[int, list[int]]:
    """Release the occurrence an entry's accepted link records; caller commits.

    The series' latest recorded occurrence is reopened: the successor its accept
    materialized is deleted, the pointer and remaining count step back, and an
    amount that differed from the series' becomes an override again (#0318).
    Rows that lost the occurrence to another proposal compete for it again. An
    older occurrence is refused or, for a delete, marked skipped. Returns the
    account and the entries to re-propose, for :func:`_repropose`.
    """
    ctx = await repo.get_current_reconciliation(session, entry.id)
    if ctx is None or ctx[0].status != LinkStatus.ACCEPTED:
        return entry.account_id, []
    link, occurrence, item, payee = ctx
    later = await repo.list_occurrences_after(session, item.id, occurrence.seq)
    recorded = [o for o in later if o.status != OccurrenceStatus.PENDING]
    if recorded:
        if older == "refuse":
            name = payee.name if payee is not None else "transfer"
            raise ValueError(
                f"a later {name} payment, due {recorded[-1].due_date.isoformat()}, "
                "is recorded; unmatch it first"
            )
        link.status = LinkStatus.REJECTED
        occurrence.status = OccurrenceStatus.SKIPPED
        occurrence.ledger_entry_id = None
        await session.flush()
        return item.account_id, []

    link.status = LinkStatus.REJECTED
    successor_links = await repo.list_occurrence_links(session, [o.id for o in later])
    orphaned = {
        other.ledger_entry_id
        for other in successor_links
        if other.status == LinkStatus.PROPOSED
    }
    await repo.delete_occurrences(session, [o.id for o in later])
    recorded_amount = occurrence.scheduled_amount
    if recorded_amount is not None and recorded_amount != item.amount:
        await repo.set_override(session, item.id, occurrence.due_date, recorded_amount)
    occurrence.status = OccurrenceStatus.PENDING
    occurrence.scheduled_amount = None
    occurrence.ledger_entry_id = None
    item.next_date = occurrence.due_date
    if item.remaining_count is not None:
        item.remaining_count += 1
    await session.flush()

    # Rows that lost this occurrence, and now have no link, compete for it again.
    # A hand-picked proposal comes back as it was; the rest go to the matcher,
    # so the occurrence ends with at most one proposal (#0440).
    lost: set[int] = set()
    by_hand: LedgerOccurrenceLink | None = None
    for other in await repo.list_occurrence_links(session, [occurrence.id]):
        if (
            other.status == LinkStatus.SUPERSEDED
            and other.ledger_entry_id != entry.id
            and await repo.get_current_reconciliation(session, other.ledger_entry_id)
            is None
            and await repo.get_proposed_entry_link(session, other.ledger_entry_id)
            is None
        ):
            lost.add(other.ledger_entry_id)
            if other.source == LinkSource.MANUAL:
                by_hand = other
    if by_hand is not None:
        by_hand.status = LinkStatus.PROPOSED
        lost.discard(by_hand.ledger_entry_id)
    await session.flush()
    return item.account_id, sorted((orphaned | lost) - {entry.id})


async def _repropose(
    session: AsyncSession, account_id: int, entry_ids: list[int]
) -> None:
    """Re-run the import matcher for rows whose proposal target was deleted."""
    if not entry_ids:
        return
    rows = await repo.get_ledger_entries(session, entry_ids)
    await propose_links_for_entries(
        session, account_id, [rows[i] for i in entry_ids if i in rows]
    )


async def match_entry_to_series(
    session: AsyncSession, entry: LedgerEntry, item_id: int
) -> LedgerEntry:
    """Create/refresh a **manual proposed** link to a series' current occurrence.

    Used by both the manual "Match to bill" affordance on an unmatched imported
    row and the reconciliation screen's "Match to a different item". The link is
    ``manual``/``proposed`` (replacing any prior proposal) and the bank's values
    win; Accept is still required to finalize. Guards: the series must exist,
    be active, share the entry's sign (kind), not already be accepted, and have
    an upcoming occurrence.
    """
    pair = await repo.get_recurring_with_payee(session, item_id)
    if pair is None:
        raise LookupError("recurring item not found")
    item, _payee = pair
    await _validate_recurring_transfer_entry(session, item, entry)
    if item.budget_only:
        raise ValueError("Budget Only bills cannot be entered or reconciled")
    if not item.active:
        raise ValueError("that series is inactive")

    # Only a QFX/OFX ``imported`` row is matchable (issue #0021): Money-imported
    # and manual rows are ``no_match`` and are never offered (or accepted for) a
    # match. The source column hides the button for them, and this guard keeps
    # the API from creating a link if it is called directly.
    if entry.source != EntrySource.IMPORTED:
        raise ValueError("this entry cannot be matched")

    entry_kind = RecurringKind.DEPOSIT if entry.amount > 0 else RecurringKind.BILL
    if item.kind != entry_kind:
        raise ValueError(
            "a positive (deposit) entry can only match a deposit, "
            "and a negative (bill) entry can only match a bill"
        )

    current = await repo.get_current_reconciliation(session, entry.id)
    if current is not None and current[0].status == LinkStatus.ACCEPTED:
        raise ValueError("this entry is already matched")

    occurrence = await repo.get_pending_occurrence(session, item_id)
    if occurrence is None:
        raise ValueError("that series has no upcoming occurrence")

    await repo.delete_proposed_links(session, entry.id)
    # The user's choice displaces another row's proposal on this occurrence;
    # that row is offered its next-best target (#0440).
    displaced = []
    for other in await repo.list_occurrence_links(session, [occurrence.id]):
        if other.status == LinkStatus.PROPOSED:
            other.status = LinkStatus.SUPERSEDED
            displaced.append(other.ledger_entry_id)
    await session.flush()
    await repo.create_occurrence_link(
        session,
        ledger_entry_id=entry.id,
        occurrence_id=occurrence.id,
        source=LinkSource.MANUAL.value,
        status=LinkStatus.PROPOSED.value,
    )
    await _repropose(session, item.account_id, displaced)
    await session.commit()
    return entry


# ---- manual-entry reconciliation (issue #0035) --------------------------------


async def manual_match_for_entry(
    session: AsyncSession, entry: LedgerEntry
) -> EntryLinkOut | None:
    """The entry's manual-entry match (proposed or accepted), or ``None``.

    A **proposed** match still references its manual entry (the user is choosing
    Accept/Unmatch); an **accepted** match has had its manual entry deleted, so
    ``manual_*`` fields are ``None`` but the entry itself is marked matched
    (``status == "accepted"``).
    """
    ctx = await repo.get_manual_match(session, entry.id)
    if ctx is None:
        return None
    link, manual = ctx
    return EntryLinkOut(
        link_id=link.id,
        status=link.status.value,
        source=link.source.value,
        manual_entry_id=link.manual_entry_id,
        manual_payee=manual.payee if manual is not None else None,
        manual_date=manual.date if manual is not None else None,
        manual_amount=str(manual.amount) if manual is not None else None,
    )


async def manual_matches_for_entries(
    session: AsyncSession, entry_ids: list[int]
) -> dict[int, EntryLinkOut]:
    """Manual-entry match payloads for many entries in ONE query (batching).

    Replaces the per-entry ``manual_match_for_entry`` N+1 in the register page
    path. Returns ``{imported_entry_id: EntryLinkOut}``; entries with no match
    are absent.
    """
    contexts = await repo.get_manual_matches(session, entry_ids)
    out: dict[int, EntryLinkOut] = {}
    for entry_id, (link, manual) in contexts.items():
        out[entry_id] = EntryLinkOut(
            link_id=link.id,
            status=link.status.value,
            source=link.source.value,
            manual_entry_id=link.manual_entry_id,
            manual_payee=manual.payee if manual is not None else None,
            manual_date=manual.date if manual is not None else None,
            manual_amount=str(manual.amount) if manual is not None else None,
        )
    return out


async def accept_entry_match(session: AsyncSession, entry: LedgerEntry) -> LedgerEntry:
    """Accept a proposed manual-entry match (issue #0035 Accept).

    The imported entry is the bank's record of the same real money, so the
    **bank's values win**: the manual entry is deleted (nothing is double-counted)
    and the link becomes ``accepted``, with ``manual_entry_id`` detached first so
    the accepted marker survives the manual row's deletion. The entry is returned
    unchanged (its ``manual_match`` now reads ``accepted``).

    When the manual entry is one leg of a transfer (issue #0160), the imported
    row is **substituted into** that leg before the manual row is deleted: the
    ``transfers`` link is repointed at the imported entry and the imported entry
    becomes ``kind=transfer``. Without that, deleting the manual leg cascaded the
    link away, orphaning the counterpart and leaving the authoritative bank rows
    unclassified — so an internal move (e.g. a credit-card payment) was counted
    as spending. Reconciling the other leg later repoints the remaining side, so
    both orders of import finish with the two imported rows linked as one
    transfer.

    A manual entry a scheduled bill or deposit was *entered* from is substituted
    the same way (issue #0235): the occurrence and its accepted
    ``ledger_occurrence_links`` row move onto the imported entry, so the bill
    stays recorded and points at the bank's own row.
    """
    link = await repo.get_proposed_entry_link(session, entry.id)
    if link is None:
        raise ValueError("no proposed manual-entry match to accept")
    manual_id = link.manual_entry_id
    if manual_id is None:
        raise ValueError("proposed manual-entry match has no manual entry")
    manual = await repo.get_ledger_entry(session, manual_id)
    if manual is None:
        raise ValueError("the manual entry no longer exists")
    await _substitute_transfer_leg(session, manual, entry)
    await _substitute_occurrence(session, manual, entry)
    if entry.label_id is None:
        entry.label_id = manual.label_id
    link.status = LinkStatus.ACCEPTED
    link.manual_entry_id = None
    await repo.delete_ledger_entry(session, manual)
    await session.commit()
    return entry


async def _substitute_transfer_leg(
    session: AsyncSession, manual: LedgerEntry, imported: LedgerEntry
) -> None:
    """Move a transfer's leg from a reconciled manual row onto the imported row.

    A no-op unless ``manual`` is actually a leg of a :class:`Transfer`. The
    repoint is flushed **before** the caller deletes the manual row, so the
    ``ON DELETE CASCADE`` on ``transfers`` no longer reaches the link and the
    surviving counterpart keeps its pair.
    """
    if manual.kind != EntryKind.TRANSFER:
        return
    transfer = await repo.get_transfer_for_entry(session, manual.id)
    if transfer is None:
        return
    existing = await repo.get_transfer_for_entry(session, imported.id)
    if existing is not None and existing.id != transfer.id:
        raise ValueError("the imported entry is already a leg of another transfer")
    if transfer.from_entry_id == manual.id:
        transfer.from_entry_id = imported.id
    else:
        transfer.to_entry_id = imported.id
    imported.kind = EntryKind.TRANSFER
    await session.flush()


async def _substitute_occurrence(
    session: AsyncSession, manual: LedgerEntry, imported: LedgerEntry
) -> None:
    """Move a scheduled occurrence from a reconciled manual row onto the import.

    A no-op unless a :class:`RecurringOccurrence` was entered from *manual*.
    Both pointers move: the occurrence's ``ledger_entry_id`` and its accepted
    :class:`LedgerOccurrenceLink`. Repointing the link matters as much as the
    occurrence — it is ``ON DELETE CASCADE``, so leaving it on the manual row
    would destroy the reconciliation and revert a paid bill to un-entered
    (#0235). The repoint is flushed **before** the caller deletes the manual row.
    """
    occurrences = await repo.list_occurrences_entered_from(session, manual.id)
    if not occurrences:
        return
    occurrence_ids = {occurrence.id for occurrence in occurrences}
    held = await repo.list_accepted_occurrence_links(session, imported.id)
    if any(link.occurrence_id not in occurrence_ids for link in held):
        # One accepted link per entry (uq_link_ledger_accepted): refuse with a
        # clear error rather than letting the repoint fail as an integrity error.
        raise ValueError("the imported entry already records a different bill")
    held_occurrences = {link.occurrence_id for link in held}
    for occurrence in occurrences:
        occurrence.ledger_entry_id = imported.id
    for link in await repo.list_accepted_occurrence_links(session, manual.id):
        if link.occurrence_id in held_occurrences:
            continue  # the imported row already carries this one; let it cascade
        link.ledger_entry_id = imported.id
    await session.flush()


async def unmatch_entry_match(session: AsyncSession, entry: LedgerEntry) -> LedgerEntry:
    """Unmatch a proposed manual-entry match (issue #0035 Unmatch).

    Declines the proposal: the link becomes ``rejected`` and both rows stay —
    the imported entry and the manual entry remain separate, each counting in
    the ledger. The entry is returned unchanged.
    """
    link = await repo.get_proposed_entry_link(session, entry.id)
    if link is None:
        raise ValueError("no proposed manual-entry match to unmatch")
    link.status = LinkStatus.REJECTED
    await session.commit()
    return entry
