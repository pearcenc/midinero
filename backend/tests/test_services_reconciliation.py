"""Unit tests for the Phase 6 reconciliation service functions.

These exercise the accept / reject / manual-match branches without a database,
by monkeypatching repository call sites on ``app.services.repo`` (same pattern
as ``test_services_recurring.py``). Integration behavior (real JSON over the
API, occurrence advancement, link persistence) is covered separately in
``test_integration.py``.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

import app.services as services
from app.models import (
    EntryKind,
    LedgerEntry,
    LedgerEntryLink,
    LedgerOccurrenceLink,
    LinkSource,
    LinkStatus,
    OccurrenceStatus,
    Payee,
    RecurringItem,
    RecurringKind,
    RecurringOccurrence,
    Transfer,
)

pytestmark = pytest.mark.usefixtures("no_overrides")


@pytest.fixture(autouse=True)
def _no_competing_links(monkeypatch) -> None:
    """Accept looks for other proposals on its occurrence (#0428); none here."""

    async def _empty(*_args, **_kwargs):
        return []

    monkeypatch.setattr(services.repo, "list_occurrence_links", _empty)


class _Session:
    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1

    async def flush(self) -> None:
        pass


def _entry(amount: str = "-30.00") -> LedgerEntry:
    return LedgerEntry(
        id=10,
        account_id=1,
        date=date(2026, 8, 12),
        amount=Decimal(amount),
        payee="Withdrawal VENMO",
        source="imported",
    )


def _item(item_id: int = 1, kind: RecurringKind = RecurringKind.BILL) -> RecurringItem:
    return RecurringItem(
        id=item_id,
        kind=kind,
        payee_id=1,
        account_id=1,
        amount=Decimal("1000.00"),
        frequency="monthly",
        next_date=date(2026, 8, 15),
        remaining_count=None,
        memo=None,
        active=True,
    )


def _payee() -> Payee:
    return Payee(id=1, name="Rent Co")


def _occ(
    occ_id: int = 1,
    seq: int = 0,
    due: date = date(2026, 8, 15),
    status: OccurrenceStatus = OccurrenceStatus.PENDING,
) -> RecurringOccurrence:
    return RecurringOccurrence(
        id=occ_id,
        item_id=1,
        seq=seq,
        due_date=due,
        scheduled_amount=Decimal("1000.00"),
        status=status,
        ledger_entry_id=None,
    )


def _link(
    status: LinkStatus = LinkStatus.PROPOSED,
    source: LinkSource = LinkSource.AUTO,
    occ_id: int = 1,
) -> LedgerOccurrenceLink:
    return LedgerOccurrenceLink(
        id=5,
        ledger_entry_id=10,
        occurrence_id=occ_id,
        source=source,
        status=status,
    )


async def test_reconciliation_for_entry_returns_out_or_none(monkeypatch) -> None:
    ctx = (_link(), _occ(), _item(), _payee())

    async def fake_link(_s, _eid):
        return ctx

    monkeypatch.setattr(services.repo, "get_current_reconciliation", fake_link)
    session = _Session()
    out = await services.reconciliation_for_entry(session, _entry())
    assert out is not None
    assert out.status == "proposed"
    assert out.source == "auto"
    assert out.kind == "bill"
    assert out.occurrence_id == 1
    assert out.due_date == date(2026, 8, 15)
    assert out.scheduled_amount == "1000.00"
    assert out.item_id == 1
    assert out.series_payee == "Rent Co"
    assert out.link_id == 5

    async def fake_none(_s, _eid):
        return None

    monkeypatch.setattr(services.repo, "get_current_reconciliation", fake_none)
    assert await services.reconciliation_for_entry(session, _entry()) is None


async def test_accept_marks_entered_advances_and_keeps_entry(monkeypatch) -> None:
    occ = _occ()
    created_occ: list = []
    ctx = (_link(), occ, _item(), _payee())

    async def fake_link(_s, _eid):
        return ctx

    async def fake_create_occ(_s, **kw):
        created_occ.append((kw["seq"], kw["due_date"], kw.get("scheduled_amount")))

    monkeypatch.setattr(services.repo, "get_current_reconciliation", fake_link)
    monkeypatch.setattr(services.repo, "create_occurrence", fake_create_occ)
    labelled: list[tuple[int, int | None]] = []

    async def fake_set_label(_s, entry_id, label_id):
        labelled.append((entry_id, label_id))

    monkeypatch.setattr(services.repo, "set_entry_label", fake_set_label)

    session = _Session()
    entry = _entry()
    ctx[2].label_id = 20
    returned = await services.accept_occurrence_link(session, entry)
    assert returned is entry  # bank values win: the entry object is untouched
    assert occ.status == OccurrenceStatus.ENTERED
    assert occ.ledger_entry_id == 10
    assert ctx[0].status == LinkStatus.ACCEPTED
    # Advanced monthly from the entered 08-15 due date -> 09-15.
    assert created_occ == [(1, date(2026, 9, 15), None)]
    # The unlabelled bank row takes the series label.
    assert labelled == [(10, 20)]
    assert session.commits == 1


async def test_accept_keeps_the_bank_rows_own_label(monkeypatch) -> None:
    """A labelled bank row keeps its label; the series label never replaces it."""
    ctx = (_link(), _occ(), _item(), _payee())
    ctx[2].label_id = 20

    async def fake_link(_s, _eid):
        return ctx

    async def fake_create_occ(_s, **_kw):
        return None

    async def unexpected(*_args):
        raise AssertionError("a labelled bank row must not be relabelled")

    monkeypatch.setattr(services.repo, "get_current_reconciliation", fake_link)
    monkeypatch.setattr(services.repo, "create_occurrence", fake_create_occ)
    monkeypatch.setattr(services.repo, "set_entry_label", unexpected)

    entry = _entry()
    entry.label_id = 9
    await services.accept_occurrence_link(_Session(), entry)
    assert entry.label_id == 9


async def test_accept_requires_proposed_link(monkeypatch) -> None:
    ctx = (
        _link(status=LinkStatus.ACCEPTED),
        _occ(status=OccurrenceStatus.ENTERED),
        _item(),
        _payee(),
    )

    async def fake_link(_s, _eid):
        return ctx

    monkeypatch.setattr(services.repo, "get_current_reconciliation", fake_link)
    with pytest.raises(ValueError):
        await services.accept_occurrence_link(_Session(), _entry())


async def test_accept_rejects_already_recorded_occurrence(monkeypatch) -> None:
    occ = _occ(status=OccurrenceStatus.ENTERED, seq=1)
    ctx = (_link(), occ, _item(), _payee())

    async def fake_link(_s, _eid):
        return ctx

    monkeypatch.setattr(services.repo, "get_current_reconciliation", fake_link)
    with pytest.raises(ValueError):
        await services.accept_occurrence_link(_Session(), _entry())


async def test_reject_marks_proposed_link_rejected(monkeypatch) -> None:
    link = _link()

    async def fake_link(_s, _eid):
        return (link, _occ(), _item(), _payee())

    monkeypatch.setattr(services.repo, "get_current_reconciliation", fake_link)
    session = _Session()
    entry = _entry()
    assert await services.reject_occurrence_link(session, entry) is entry
    assert link.status == LinkStatus.REJECTED
    assert session.commits == 1


async def test_reject_requires_proposed_link(monkeypatch) -> None:
    async def fake_link(_s, _eid):
        return (_link(status=LinkStatus.ACCEPTED), _occ(), _item(), _payee())

    monkeypatch.setattr(services.repo, "get_current_reconciliation", fake_link)
    with pytest.raises(ValueError):
        await services.reject_occurrence_link(_Session(), _entry())


async def test_match_creates_manual_proposed_link(monkeypatch) -> None:
    created: list[tuple] = []
    deleted: list[int] = []

    async def fake_pair(_s, _item_id):
        return (_item(), _payee())

    async def fake_current(_s, _eid):
        return None

    async def fake_pending(_s, _item_id):
        return _occ()

    async def fake_delete(_s, eid):
        deleted.append(eid)

    async def fake_create(_s, **kw):
        created.append((kw["source"], kw["status"], kw["occurrence_id"]))

    monkeypatch.setattr(services.repo, "get_recurring_with_payee", fake_pair)
    monkeypatch.setattr(services.repo, "get_current_reconciliation", fake_current)
    monkeypatch.setattr(services.repo, "get_pending_occurrence", fake_pending)
    monkeypatch.setattr(services.repo, "delete_proposed_links", fake_delete)
    monkeypatch.setattr(services.repo, "create_occurrence_link", fake_create)

    session = _Session()
    entry = _entry()
    assert await services.match_entry_to_series(session, entry, 1) is entry
    assert deleted == [10]  # refresh replaced the prior proposal
    assert created == [("manual", "proposed", 1)]
    assert session.commits == 1


async def test_match_guards(monkeypatch) -> None:
    async def fake_pair_missing(_s, _item_id):
        return None

    monkeypatch.setattr(services.repo, "get_recurring_with_payee", fake_pair_missing)
    with pytest.raises(LookupError):
        await services.match_entry_to_series(_Session(), _entry(), 999)

    # Inactive series.
    inactive = _item()
    inactive.active = False

    async def fake_pair_inactive(_s, _item_id):
        return (inactive, _payee())

    async def fake_none(_s, _eid):
        return None

    async def fake_pending(_s, _item_id):
        return _occ()

    async def fake_delete(_s, eid):
        pass

    async def fake_create(_s, **kw):
        pass

    monkeypatch.setattr(services.repo, "get_recurring_with_payee", fake_pair_inactive)
    monkeypatch.setattr(services.repo, "get_current_reconciliation", fake_none)
    monkeypatch.setattr(services.repo, "get_pending_occurrence", fake_pending)
    monkeypatch.setattr(services.repo, "delete_proposed_links", fake_delete)
    monkeypatch.setattr(services.repo, "create_occurrence_link", fake_create)
    with pytest.raises(ValueError):
        await services.match_entry_to_series(_Session(), _entry(), 1)

    # Wrong sign: a positive entry cannot match a bill.
    async def fake_pair_deposit(_s, _item_id):
        return (_item(), _payee())  # bill

    monkeypatch.setattr(services.repo, "get_recurring_with_payee", fake_pair_deposit)
    with pytest.raises(ValueError):
        await services.match_entry_to_series(_Session(), _entry(amount="50.00"), 1)

    # Already accepted cannot be re-matched.
    async def fake_pair_ok(_s, _item_id):
        return (_item(), _payee())

    async def fake_current_accepted(_s, _eid):
        return (_link(status=LinkStatus.ACCEPTED), _occ(), _item(), _payee())

    monkeypatch.setattr(services.repo, "get_recurring_with_payee", fake_pair_ok)
    monkeypatch.setattr(
        services.repo, "get_current_reconciliation", fake_current_accepted
    )
    with pytest.raises(ValueError):
        await services.match_entry_to_series(_Session(), _entry(), 1)

    # No upcoming occurrence.
    async def fake_current_none(_s, _eid):
        return None

    monkeypatch.setattr(services.repo, "get_current_reconciliation", fake_current_none)

    async def fake_pending_none(_s, _item_id):
        return None

    monkeypatch.setattr(services.repo, "get_pending_occurrence", fake_pending_none)
    with pytest.raises(ValueError):
        await services.match_entry_to_series(_Session(), _entry(), 1)


async def test_match_rejects_non_matchable_source(monkeypatch) -> None:
    """A no_match row (money_imported or manual, issue #0021) can never be
    matched, even when the series is otherwise a valid target."""

    async def fake_pair_ok(_s, _item_id):
        return (_item(), _payee())

    async def fake_none(_s, _eid):
        return None

    async def fake_pending(_s, _item_id):
        return _occ()

    monkeypatch.setattr(services.repo, "get_recurring_with_payee", fake_pair_ok)
    monkeypatch.setattr(services.repo, "get_current_reconciliation", fake_none)
    monkeypatch.setattr(services.repo, "get_pending_occurrence", fake_pending)

    money_entry = _entry()
    money_entry.source = "money_imported"
    with pytest.raises(ValueError):
        await services.match_entry_to_series(_Session(), money_entry, 1)

    manual_entry = _entry()
    manual_entry.source = "manual"
    with pytest.raises(ValueError):
        await services.match_entry_to_series(_Session(), manual_entry, 1)


async def test_accept_and_reject_with_no_link_raise(monkeypatch) -> None:
    async def fake_link(_s, _eid):
        return None

    monkeypatch.setattr(services.repo, "get_current_reconciliation", fake_link)
    with pytest.raises(ValueError):
        await services.accept_occurrence_link(_Session(), _entry())
    with pytest.raises(ValueError):
        await services.reject_occurrence_link(_Session(), _entry())


async def test_reconciliation_out_never_mutates(monkeypatch) -> None:
    """Compiling the ReconciliationOut must not require DB state beyond the link
    context — the bank's entry values are read, not written."""

    async def fake_link(_s, _eid):
        return (_link(), _occ(), _item(), _payee())

    monkeypatch.setattr(services.repo, "get_current_reconciliation", fake_link)
    out = await services.reconciliation_for_entry(_Session(), _entry())
    assert out is not None
    assert out.scheduled_amount == "1000.00"


# ---- issue #0160: accepting a QFX match keeps a transfer's identity ----------


def _transfer_leg(entry_id: int, amount: str) -> LedgerEntry:
    """A manual transfer leg, as the reconciliation Accept path sees it."""
    return LedgerEntry(
        id=entry_id,
        account_id=1 if amount.startswith("-") else 2,
        date=date(2026, 8, 12),
        amount=Decimal(amount),
        payee="Transfer",
        source="manual",
        kind=EntryKind.TRANSFER,
    )


def _patch_accept(
    monkeypatch,
    *,
    manual: LedgerEntry,
    link: LedgerEntryLink,
    transfers: list,
    occurrences: list[RecurringOccurrence] | None = None,
    occurrence_links: list[LedgerOccurrenceLink] | None = None,
) -> list[LedgerEntry]:
    """Wire the Accept path's repo calls; returns the list of deleted rows."""
    deleted: list[LedgerEntry] = []
    occs = occurrences or []
    occ_links = occurrence_links or []

    async def fake_proposed(_s, _eid):
        return link

    async def fake_get_entry(_s, entry_id):
        return manual if entry_id == manual.id else None

    async def fake_transfer_for_entry(_s, entry_id):
        for t in transfers:
            if entry_id in (t.from_entry_id, t.to_entry_id):
                return t
        return None

    async def fake_entered_from(_s, entry_id):
        return [o for o in occs if o.ledger_entry_id == entry_id]

    async def fake_accepted_links(_s, entry_id):
        return [
            occ_link
            for occ_link in occ_links
            if occ_link.ledger_entry_id == entry_id
            and occ_link.status == LinkStatus.ACCEPTED
        ]

    async def fake_delete(_s, entry):
        deleted.append(entry)

    monkeypatch.setattr(services.repo, "get_proposed_entry_link", fake_proposed)
    monkeypatch.setattr(services.repo, "get_ledger_entry", fake_get_entry)
    monkeypatch.setattr(
        services.repo, "get_transfer_for_entry", fake_transfer_for_entry
    )
    monkeypatch.setattr(
        services.repo, "list_occurrences_entered_from", fake_entered_from
    )
    monkeypatch.setattr(
        services.repo, "list_accepted_occurrence_links", fake_accepted_links
    )
    monkeypatch.setattr(services.repo, "delete_ledger_entry", fake_delete)
    return deleted


async def test_accept_substitutes_imported_row_into_the_from_leg(monkeypatch) -> None:
    """Issue #0160: accepting the From leg's match repoints the transfer at the
    imported row and marks it a transfer — the link is not cascaded away."""
    manual = _transfer_leg(51, "-450.00")
    transfer = Transfer(id=7, from_entry_id=51, to_entry_id=52)
    link = LedgerEntryLink(
        id=1,
        imported_entry_id=10,
        manual_entry_id=51,
        source=LinkSource.AUTO,
        status=LinkStatus.PROPOSED,
    )
    deleted = _patch_accept(monkeypatch, manual=manual, link=link, transfers=[transfer])

    imported = _entry(amount="-450.00")
    await services.accept_entry_match(_Session(), imported)

    assert transfer.from_entry_id == imported.id
    assert transfer.to_entry_id == 52
    assert imported.kind == EntryKind.TRANSFER
    assert link.status == LinkStatus.ACCEPTED
    assert link.manual_entry_id is None
    assert [e.id for e in deleted] == [51]


async def test_accept_substitutes_imported_row_into_the_to_leg(monkeypatch) -> None:
    """The same substitution works from the To side (either import order)."""
    manual = _transfer_leg(52, "450.00")
    transfer = Transfer(id=7, from_entry_id=51, to_entry_id=52)
    link = LedgerEntryLink(
        id=1,
        imported_entry_id=10,
        manual_entry_id=52,
        source=LinkSource.AUTO,
        status=LinkStatus.PROPOSED,
    )
    _patch_accept(monkeypatch, manual=manual, link=link, transfers=[transfer])

    imported = _entry(amount="450.00")
    await services.accept_entry_match(_Session(), imported)

    assert transfer.from_entry_id == 51
    assert transfer.to_entry_id == imported.id
    assert imported.kind == EntryKind.TRANSFER


async def test_accept_of_a_plain_manual_row_does_not_touch_kind(monkeypatch) -> None:
    """A non-transfer manual entry reconciles exactly as before (#0035)."""
    manual = LedgerEntry(
        id=51,
        account_id=1,
        date=date(2026, 8, 12),
        amount=Decimal("-30.00"),
        payee="Withdrawal VENMO",
        source="manual",
        kind=EntryKind.MANUAL,
    )
    link = LedgerEntryLink(
        id=1,
        imported_entry_id=10,
        manual_entry_id=51,
        source=LinkSource.AUTO,
        status=LinkStatus.PROPOSED,
    )
    deleted = _patch_accept(monkeypatch, manual=manual, link=link, transfers=[])

    imported = _entry()
    imported.kind = EntryKind.MANUAL
    await services.accept_entry_match(_Session(), imported)

    assert imported.kind == EntryKind.MANUAL
    assert link.status == LinkStatus.ACCEPTED
    assert [e.id for e in deleted] == [51]


async def test_accept_refuses_to_reuse_a_row_that_is_already_a_leg(
    monkeypatch,
) -> None:
    """The unique From/To keys can only hold one transfer per row: refuse with a
    clear error rather than letting the repoint fail as an integrity error."""
    manual = _transfer_leg(51, "-450.00")
    transfer = Transfer(id=7, from_entry_id=51, to_entry_id=52)
    other = Transfer(id=8, from_entry_id=10, to_entry_id=99)
    link = LedgerEntryLink(
        id=1,
        imported_entry_id=10,
        manual_entry_id=51,
        source=LinkSource.AUTO,
        status=LinkStatus.PROPOSED,
    )
    deleted = _patch_accept(
        monkeypatch, manual=manual, link=link, transfers=[transfer, other]
    )

    with pytest.raises(ValueError):
        await services.accept_entry_match(_Session(), _entry(amount="-450.00"))
    assert transfer.from_entry_id == 51
    assert deleted == []


async def test_accept_tolerates_a_transfer_row_with_no_link(monkeypatch) -> None:
    """An already-orphaned transfer leg (no ``transfers`` row) still reconciles:
    the Accept path is defensive rather than raising on legacy data."""
    manual = _transfer_leg(51, "-450.00")
    link = LedgerEntryLink(
        id=1,
        imported_entry_id=10,
        manual_entry_id=51,
        source=LinkSource.AUTO,
        status=LinkStatus.PROPOSED,
    )
    deleted = _patch_accept(monkeypatch, manual=manual, link=link, transfers=[])

    imported = _entry(amount="-450.00")
    imported.kind = EntryKind.MANUAL
    await services.accept_entry_match(_Session(), imported)

    assert imported.kind == EntryKind.MANUAL
    assert link.status == LinkStatus.ACCEPTED
    assert [e.id for e in deleted] == [51]


# ---- issue #0235: accepting a match to an entered bill keeps the occurrence ---


def _entered_manual(entry_id: int = 51) -> LedgerEntry:
    """The manual row a scheduled bill was entered from."""
    return LedgerEntry(
        id=entry_id,
        account_id=1,
        date=date(2026, 8, 31),
        amount=Decimal("-1000.00"),
        payee="Rent Co",
        source="manual",
        kind=EntryKind.MANUAL,
    )


def _entry_link(manual_id: int = 51) -> LedgerEntryLink:
    return LedgerEntryLink(
        id=1,
        imported_entry_id=10,
        manual_entry_id=manual_id,
        source=LinkSource.AUTO,
        status=LinkStatus.PROPOSED,
    )


async def test_accept_substitutes_the_imported_row_into_an_entered_occurrence(
    monkeypatch,
) -> None:
    """Issue #0235: the occurrence and its accepted link both move onto the
    bank's row, so the bill stays recorded and the delete cannot be refused."""
    manual = _entered_manual()
    occurrence = _occ(status=OccurrenceStatus.ENTERED)
    occurrence.ledger_entry_id = manual.id
    occ_link = LedgerOccurrenceLink(
        id=10,
        ledger_entry_id=manual.id,
        occurrence_id=occurrence.id,
        source=LinkSource.MANUAL,
        status=LinkStatus.ACCEPTED,
    )
    deleted = _patch_accept(
        monkeypatch,
        manual=manual,
        link=_entry_link(),
        transfers=[],
        occurrences=[occurrence],
        occurrence_links=[occ_link],
    )

    imported = _entry(amount="-1000.00")
    await services.accept_entry_match(_Session(), imported)

    assert occurrence.ledger_entry_id == imported.id
    assert occurrence.status == OccurrenceStatus.ENTERED
    assert occ_link.ledger_entry_id == imported.id
    assert [e.id for e in deleted] == [manual.id]


async def test_accept_of_a_manual_row_with_no_occurrence_is_unchanged(
    monkeypatch,
) -> None:
    """A manual row no bill was entered from reconciles exactly as before."""
    manual = _entered_manual()
    other = _occ(occ_id=2, status=OccurrenceStatus.ENTERED)
    other.ledger_entry_id = 99
    deleted = _patch_accept(
        monkeypatch,
        manual=manual,
        link=_entry_link(),
        transfers=[],
        occurrences=[other],
    )

    await services.accept_entry_match(_Session(), _entry(amount="-1000.00"))

    assert other.ledger_entry_id == 99
    assert [e.id for e in deleted] == [manual.id]


async def test_accept_refuses_when_the_import_already_records_another_bill(
    monkeypatch,
) -> None:
    """One accepted occurrence link per entry: refuse with a clear error rather
    than letting the repoint fail as an integrity error."""
    manual = _entered_manual()
    occurrence = _occ(status=OccurrenceStatus.ENTERED)
    occurrence.ledger_entry_id = manual.id
    held = LedgerOccurrenceLink(
        id=11,
        ledger_entry_id=10,
        occurrence_id=7,
        source=LinkSource.AUTO,
        status=LinkStatus.ACCEPTED,
    )
    deleted = _patch_accept(
        monkeypatch,
        manual=manual,
        link=_entry_link(),
        transfers=[],
        occurrences=[occurrence],
        occurrence_links=[held],
    )

    with pytest.raises(ValueError):
        await services.accept_entry_match(_Session(), _entry(amount="-1000.00"))
    assert occurrence.ledger_entry_id == manual.id
    assert deleted == []


async def test_accept_leaves_a_duplicate_accepted_link_to_cascade(
    monkeypatch,
) -> None:
    """When the imported row already carries an accepted link to the *same*
    occurrence, the manual row's copy is left alone (it cascades on delete)
    rather than repointed into a second accepted link on one entry."""
    manual = _entered_manual()
    occurrence = _occ(status=OccurrenceStatus.ENTERED)
    occurrence.ledger_entry_id = manual.id
    held = LedgerOccurrenceLink(
        id=11,
        ledger_entry_id=10,
        occurrence_id=occurrence.id,
        source=LinkSource.AUTO,
        status=LinkStatus.ACCEPTED,
    )
    stale = LedgerOccurrenceLink(
        id=10,
        ledger_entry_id=manual.id,
        occurrence_id=occurrence.id,
        source=LinkSource.MANUAL,
        status=LinkStatus.ACCEPTED,
    )
    deleted = _patch_accept(
        monkeypatch,
        manual=manual,
        link=_entry_link(),
        transfers=[],
        occurrences=[occurrence],
        occurrence_links=[held, stale],
    )

    await services.accept_entry_match(_Session(), _entry(amount="-1000.00"))

    assert occurrence.ledger_entry_id == 10
    assert stale.ledger_entry_id == manual.id
    assert held.ledger_entry_id == 10
    assert [e.id for e in deleted] == [manual.id]
