"""DB-free tests for the import-match orchestration (``app.services``).

Drives :func:`app.services.propose_links_for_entries` with the repository
functions monkeypatched (no database) and the real pure matcher, pinning the
service contract: it fetches the account's bill and manual candidates, assigns
each entry at most one target and each target at most one entry with the pure
``matching.assign`` (issues #0041, #0440), refreshes (clears) any prior auto
proposal of either kind, and writes one ``auto``/``proposed`` link per confident
assignment — nothing otherwise.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from app import matching, services
from app.models import EntrySource, LedgerEntry, LinkStatus


class _Session:
    async def flush(self) -> None:
        pass

    async def commit(self) -> None:
        pass


def _entry(
    entry_id: int, account_id: int, payee: str, amount: Decimal, entry_date: date
) -> LedgerEntry:
    return LedgerEntry(
        id=entry_id,
        account_id=account_id,
        date=entry_date,
        amount=amount,
        payee=payee,
        source=EntrySource.IMPORTED,
    )


def _bill_candidates() -> list[matching.MatchCandidate]:
    return [
        matching.MatchCandidate(
            occurrence_id=10,
            account_id=1,
            kind="bill",
            payee="Acme Power",
            scheduled_amount=Decimal("380.00"),
            due_date=date(2026, 9, 1),
        ),
        matching.MatchCandidate(
            occurrence_id=20,
            account_id=1,
            kind="deposit",
            payee="Payroll",
            scheduled_amount=Decimal("2500.00"),
            due_date=date(2026, 9, 4),
        ),
    ]


def _manual_candidates() -> list[matching.ManualCandidate]:
    return [
        matching.ManualCandidate(
            entry_id=501,
            account_id=1,
            payee="Acme Power",
            amount=Decimal("-380.00"),
            entry_date=date(2026, 9, 1),
        ),
        matching.ManualCandidate(
            entry_id=502,
            account_id=1,
            payee="Payroll",
            amount=Decimal("2500.00"),
            entry_date=date(2026, 9, 4),
        ),
    ]


async def _default_bills(_s, _a) -> list[matching.MatchCandidate]:
    return _bill_candidates()


async def _default_manuals(_s, _a) -> list[matching.ManualCandidate]:
    return _manual_candidates()


async def _noop(_s, _eid) -> None:
    return None


async def _no_links(_s, _ids) -> list:
    return []


def _patch_repo(monkeypatch, **fakes) -> None:
    """Install the given repo fakes; any not provided use the defaults."""
    defaults = {
        "list_match_candidates": _default_bills,
        "list_manual_match_candidates": _default_manuals,
        "delete_auto_proposed_links": _noop,
        "delete_auto_proposed_entry_links": _noop,
        "list_occurrence_links": _no_links,
    }
    for name, impl in {**defaults, **fakes}.items():
        monkeypatch.setattr(services.repo, name, impl)


async def test_bill_path_alone_creates_occurrence_link(monkeypatch) -> None:
    # A bill entry with a confident occurrence match and no manual match gets the
    # occurrence link — the bill path alone behaves as it always did (#0041).
    creates: list[dict] = []
    entry_creates: list[dict] = []

    async def fake_create_occurrence(
        _s, *, ledger_entry_id, occurrence_id, source, status
    ):
        creates.append(
            {
                "eid": ledger_entry_id,
                "oid": occurrence_id,
                "source": source,
                "status": status,
            }
        )

    async def fake_create_entry(
        _s, *, imported_entry_id, manual_entry_id, source, status
    ):
        entry_creates.append({"eid": imported_entry_id, "mid": manual_entry_id})

    async def no_manual(_s, _a):
        return []

    _patch_repo(
        monkeypatch,
        list_manual_match_candidates=no_manual,
        create_occurrence_link=fake_create_occurrence,
        create_entry_link=fake_create_entry,
    )

    entries = [
        # A bill entry that exactly matches the Acme Power occurrence.
        _entry(1, 1, "Acme Power", Decimal("-380.00"), date(2026, 9, 1)),
        # A deposit-style entry with no matching candidate (no confident match).
        _entry(2, 1, "Totally Unknown", Decimal("45.50"), date(2026, 9, 1)),
    ]

    await services.propose_links_for_entries(_Session(), 1, entries)

    assert len(creates) == 1
    assert creates[0]["eid"] == 1
    assert creates[0]["oid"] == 10
    assert creates[0]["source"] == "auto"
    assert creates[0]["status"] == LinkStatus.PROPOSED.value
    assert entry_creates == []


async def test_manual_path_alone_creates_entry_link(monkeypatch) -> None:
    # With no bill candidates, a confident manual match produces the manual-entry
    # link (and never an occurrence link).
    creates: list[dict] = []
    entry_creates: list[dict] = []

    async def fake_create_occurrence(_s, **kwargs):
        creates.append(kwargs)

    async def fake_create_entry(
        _s, *, imported_entry_id, manual_entry_id, source, status
    ):
        entry_creates.append(
            {
                "eid": imported_entry_id,
                "mid": manual_entry_id,
                "source": source,
                "status": status,
            }
        )

    async def no_bill(_s, _a):
        return []

    _patch_repo(
        monkeypatch,
        list_match_candidates=no_bill,
        create_occurrence_link=fake_create_occurrence,
        create_entry_link=fake_create_entry,
    )

    await services.propose_links_for_entries(
        _Session(),
        1,
        [_entry(1, 1, "Acme Power", Decimal("-380.00"), date(2026, 9, 1))],
    )

    assert creates == []
    assert len(entry_creates) == 1
    assert entry_creates[0]["eid"] == 1
    assert entry_creates[0]["mid"] == 501
    assert entry_creates[0]["source"] == "auto"
    assert entry_creates[0]["status"] == LinkStatus.PROPOSED.value


async def test_exact_manual_outranks_in_tolerance_bill(monkeypatch) -> None:
    # Issue #0041 regression: a row whose manual counterpart is an exact
    # date+amount match must resolve to the manual entry, not a merely
    # in-tolerance scheduled bill (here ~$200 off, so the bill still scores
    # confidently at ~0.67 and would previously have been proposed side by side).
    occurrence_creates: list[int] = []
    entry_creates: list[dict] = []

    async def fake_create_occurrence(_s, *, ledger_entry_id, occurrence_id, **kw):
        occurrence_creates.append(ledger_entry_id)

    async def fake_create_entry(_s, *, imported_entry_id, manual_entry_id, **kw):
        entry_creates.append({"eid": imported_entry_id, "mid": manual_entry_id})

    # The bill is ~$200 off (amount score ~0.667) but same date, so it clears
    # CONFIDENT_THRESHOLD on its own — the old bug proposed it anyway.
    async def off_bill(_s, _a):
        return [
            matching.MatchCandidate(
                occurrence_id=10,
                account_id=1,
                kind="bill",
                payee="Totally Unrelated Utility",
                scheduled_amount=Decimal("600.00"),
                due_date=date(2026, 9, 1),
            )
        ]

    async def exact_manual(_s, _a):
        return [
            matching.ManualCandidate(
                entry_id=501,
                account_id=1,
                payee="Acme Power",
                amount=Decimal("-400.00"),
                entry_date=date(2026, 9, 1),
            )
        ]

    _patch_repo(
        monkeypatch,
        list_match_candidates=off_bill,
        list_manual_match_candidates=exact_manual,
        create_occurrence_link=fake_create_occurrence,
        create_entry_link=fake_create_entry,
    )

    await services.propose_links_for_entries(
        _Session(),
        1,
        [_entry(1, 1, "Acme Power", Decimal("-400.00"), date(2026, 9, 1))],
    )

    # The manual path wins: exactly one link, to the manual entry — no bill link.
    assert occurrence_creates == []
    assert len(entry_creates) == 1
    assert entry_creates[0] == {"eid": 1, "mid": 501}


async def test_bill_wins_when_stronger_than_weak_manual(monkeypatch) -> None:
    # Arbitration prefers the higher score either way: an exact occurrence match
    # (1.0) beats a merely-date-and-amount manual (0.8) with a disjoint payee.
    occurrence_creates: list[dict] = []
    entry_creates: list[dict] = []

    async def fake_create_occurrence(_s, *, ledger_entry_id, occurrence_id, **kw):
        occurrence_creates.append({"eid": ledger_entry_id, "oid": occurrence_id})

    async def fake_create_entry(_s, *, imported_entry_id, manual_entry_id, **kw):
        entry_creates.append({"eid": imported_entry_id, "mid": manual_entry_id})

    async def exact_bill(_s, _a):
        return [
            matching.MatchCandidate(
                occurrence_id=10,
                account_id=1,
                kind="bill",
                payee="Acme Power",
                scheduled_amount=Decimal("380.00"),
                due_date=date(2026, 9, 1),
            )
        ]

    async def weak_manual(_s, _a):
        return [
            matching.ManualCandidate(
                entry_id=501,
                account_id=1,
                payee="Disjoint Payee",
                amount=Decimal("-380.00"),
                entry_date=date(2026, 9, 1),
            )
        ]

    _patch_repo(
        monkeypatch,
        list_match_candidates=exact_bill,
        list_manual_match_candidates=weak_manual,
        create_occurrence_link=fake_create_occurrence,
        create_entry_link=fake_create_entry,
    )

    await services.propose_links_for_entries(
        _Session(),
        1,
        [_entry(1, 1, "Acme Power", Decimal("-380.00"), date(2026, 9, 1))],
    )

    assert occurrence_creates == [{"eid": 1, "oid": 10}]
    assert entry_creates == []


async def test_refresh_deletes_both_link_kinds_for_every_row(monkeypatch) -> None:
    # The refresh clears any prior auto proposal of *both* kinds, for every row
    # including the no-match one, so re-proposing is idempotent.
    orders: dict[str, list[int]] = {"occ": [], "entry": []}
    occurrence_creates: list[int] = []
    entry_creates: list[int] = []

    async def fake_del_occ(_s, eid):
        orders["occ"].append(eid)

    async def fake_del_entry(_s, eid):
        orders["entry"].append(eid)

    async def fake_create_occ(_s, *, ledger_entry_id, **kw):
        occurrence_creates.append(ledger_entry_id)

    async def fake_create_entry(_s, *, imported_entry_id, **kw):
        entry_creates.append(imported_entry_id)

    _patch_repo(
        monkeypatch,
        delete_auto_proposed_links=fake_del_occ,
        delete_auto_proposed_entry_links=fake_del_entry,
        create_occurrence_link=fake_create_occ,
        create_entry_link=fake_create_entry,
    )

    entries = [
        _entry(1, 1, "Acme Power", Decimal("-380.00"), date(2026, 9, 1)),
        _entry(2, 1, "Totally Unknown", Decimal("45.50"), date(2026, 9, 1)),
    ]
    await services.propose_links_for_entries(_Session(), 1, entries)

    assert orders == {"occ": [1, 2], "entry": [1, 2]}
    # Entry 1 ties (exact bill vs exact manual) -> arbitration picks the bill, so
    # it gets the occurrence link and no entry link; entry 2 has no match.
    assert occurrence_creates == [1]
    assert entry_creates == []


async def test_does_not_reuse_same_manual_entry(monkeypatch) -> None:
    # Two identical imported rows must not both be proposed the same manual
    # entry: the lower id takes it and the other gets nothing. (No bill
    # candidates, so this isolates the manual-path invariant.)
    entry_creates: list[int] = []
    occurrence_creates: list[int] = []

    async def fake_create_occurrence(_s, *, ledger_entry_id, **kw):
        occurrence_creates.append(ledger_entry_id)

    async def fake_create_entry(_s, *, imported_entry_id, **kw):
        entry_creates.append(imported_entry_id)

    async def no_bill(_s, _a):
        return []

    _patch_repo(
        monkeypatch,
        list_match_candidates=no_bill,
        create_occurrence_link=fake_create_occurrence,
        create_entry_link=fake_create_entry,
    )

    same = _entry(1, 1, "Acme Power", Decimal("-380.00"), date(2026, 9, 1))
    dup = _entry(2, 1, "Acme Power", Decimal("-380.00"), date(2026, 9, 1))
    await services.propose_links_for_entries(_Session(), 1, [same, dup])

    # Only the first gets a link (to the manual); the second finds nothing.
    assert entry_creates == [1]
    assert occurrence_creates == []
