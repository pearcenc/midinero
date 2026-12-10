"""DB-free unit tests for the ledger search API router + like escaping."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from fastapi import HTTPException

from app.api import ledger_search
from app.models import Account, AccountKind, EntryKind, EntrySource, Label, LedgerEntry
from app.repositories import LedgerSearch, _like_escape


@pytest.fixture(autouse=True)
def _no_enrichment(monkeypatch) -> None:
    """Default every batched enrichment lookup to empty."""

    async def fake_overrides(_s, _entry_ids):
        return {}

    async def fake_labels_many(_s, _entry_ids):
        return {}

    async def fake_accepted(_s, _entry_ids):
        return set()

    monkeypatch.setattr(ledger_search.repo, "get_overrides", fake_overrides)
    monkeypatch.setattr(ledger_search.repo, "list_entry_labels_many", fake_labels_many)
    monkeypatch.setattr(ledger_search.repo, "accepted_link_entry_ids", fake_accepted)


class _Session:
    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1

    async def flush(self) -> None:
        pass


def _account(name: str = "Checking", account_id: int = 1) -> Account:
    return Account(
        id=account_id,
        name=name,
        kind=AccountKind.CHECKING,
        institution_name=None,
    )


def _entry(
    i: int, account_id: int = 1, amount: str = "10.00", payee: str = ""
) -> LedgerEntry:
    return LedgerEntry(
        id=i,
        account_id=account_id,
        date=date(2026, 1, i),
        amount=Decimal(amount),
        payee=payee,
        memo=None,
        check_num=None,
        kind=EntryKind.MANUAL,
        source=EntrySource.MANUAL,
    )


async def test_search_returns_entries_with_account_and_no_balance(monkeypatch) -> None:
    async def fake_accounts(_s):
        return [_account("Checking", 1), _account("Savings", 2)]

    async def fake_search(
        _s,
        *,
        q,
        account_ids,
        date_from,
        date_to,
        amount_min,
        amount_max,
        kind,
        label,
        limit,
        before,
        label_scope=None,
        budget_direction=None,
    ) -> LedgerSearch:
        assert q == "coffee"
        assert account_ids is None
        return LedgerSearch(
            entries=[_entry(1, 2, "-5.00", "Starbucks Coffee")],
            total_matches=42,
            total_sum=Decimal("-210.00"),
            has_older=False,
            has_newer=False,
        )

    monkeypatch.setattr(ledger_search.repo, "list_accounts", fake_accounts)
    monkeypatch.setattr(ledger_search.repo, "search_ledger", fake_search)

    out = await ledger_search.search_ledger(_Session(), q="coffee")

    assert out.total_matches == 42
    assert out.total_sum == "-210.00"
    assert out.prev_cursor is None
    assert out.next_cursor is None
    (match,) = out.entries
    assert match.account_id == 2
    assert match.account_name == "Savings"
    assert match.amount == "-5.00"
    assert match.payee == "Starbucks Coffee"
    # No running-balance field on search results.
    assert not hasattr(match, "running_balance")


async def test_search_account_filter_requires_existing_account(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account | None:
        return None

    async def fake_search(_s, **kw) -> LedgerSearch:
        raise AssertionError("search must not run for a missing account")

    monkeypatch.setattr(ledger_search.repo, "get_account", fake_get)
    monkeypatch.setattr(ledger_search.repo, "search_ledger", fake_search)

    with pytest.raises(HTTPException) as exc:
        await ledger_search.search_ledger(_Session(), account_id=99)
    assert exc.value.status_code == 404


async def test_search_account_filter_passes_account_ids(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account:
        return _account(account_id=3)

    async def fake_search(
        _s,
        *,
        account_ids,
        q,
        date_from,
        date_to,
        amount_min,
        amount_max,
        kind,
        label,
        limit,
        before,
        label_scope=None,
        budget_direction=None,
    ) -> LedgerSearch:
        assert account_ids == [3]
        return LedgerSearch(
            entries=[],
            total_matches=0,
            total_sum=Decimal("0"),
            has_older=False,
            has_newer=False,
        )

    monkeypatch.setattr(ledger_search.repo, "get_account", fake_get)
    monkeypatch.setattr(ledger_search.repo, "search_ledger", fake_search)

    async def fake_accounts(_s) -> list[Account]:
        return []

    monkeypatch.setattr(ledger_search.repo, "list_accounts", fake_accounts)

    out = await ledger_search.search_ledger(_Session(), account_id=3)
    assert out.entries == []
    assert out.total_matches == 0


def _labelled_selection(monkeypatch, label_ids: dict[int, int | None]) -> None:
    """Every search matches the given entries, each carrying its one label."""
    selected = {i: _entry(i) for i in label_ids}
    for i, label_id in label_ids.items():
        selected[i].label_id = label_id

    async def fake_search_ids(_s, **_kwargs):
        return list(label_ids)

    async def fake_entries(_s, ids):
        return {i: selected[i] for i in ids}

    monkeypatch.setattr(ledger_search.repo, "search_ledger_ids", fake_search_ids)
    monkeypatch.setattr(ledger_search.repo, "get_ledger_entries", fake_entries)


async def test_label_selection_reads_complete_select_all_set_and_honors_exclusions(
    monkeypatch,
) -> None:
    _labelled_selection(monkeypatch, {1: 7, 2: 8, 3: 7})
    out = await ledger_search.search_label_selection(
        ledger_search.LedgerSearchSelection(select_all=True, excluded_entry_ids=[2]),
        _Session(),
    )
    assert (out.uniform, out.label_id) == (True, 7)


async def test_label_selection_reports_mixed_labels_as_not_uniform(
    monkeypatch,
) -> None:
    _labelled_selection(monkeypatch, {1: 7, 2: None})
    out = await ledger_search.search_label_selection(
        ledger_search.LedgerSearchSelection(select_all=True), _Session()
    )
    assert (out.uniform, out.label_id) == (False, None)


async def test_label_selection_reports_an_all_unlabelled_selection_as_uniform(
    monkeypatch,
) -> None:
    _labelled_selection(monkeypatch, {1: None, 2: None})
    out = await ledger_search.search_label_selection(
        ledger_search.LedgerSearchSelection(entry_ids=[1, 2]), _Session()
    )
    assert (out.uniform, out.label_id) == (True, None)


async def test_search_rejects_inverted_date_range(monkeypatch) -> None:
    monkeypatch.setattr(
        ledger_search.repo,
        "search_ledger",
        lambda _s, **kw: (_ for _ in ()).throw(AssertionError("must not run")),
    )
    with pytest.raises(HTTPException) as exc:
        await ledger_search.search_ledger(
            _Session(), date_from=date(2026, 2, 1), date_to=date(2026, 1, 1)
        )
    assert exc.value.status_code == 400


async def test_search_rejects_invalid_amount(monkeypatch) -> None:
    monkeypatch.setattr(
        ledger_search.repo,
        "search_ledger",
        lambda _s, **kw: (_ for _ in ()).throw(AssertionError("must not run")),
    )
    with pytest.raises(HTTPException) as exc:
        await ledger_search.search_ledger(_Session(), amount_max="not-a-number")
    assert exc.value.status_code == 422


async def test_search_sets_prev_cursor_when_older_exist(monkeypatch) -> None:
    async def fake_accounts(_s):
        return [_account(account_id=1)]

    async def fake_search(_s, **kw) -> LedgerSearch:
        return LedgerSearch(
            entries=[_entry(1), _entry(2)],
            total_matches=5,
            total_sum=Decimal("0"),
            has_older=True,
            has_newer=False,
        )

    monkeypatch.setattr(ledger_search.repo, "list_accounts", fake_accounts)
    monkeypatch.setattr(ledger_search.repo, "search_ledger", fake_search)

    out = await ledger_search.search_ledger(_Session(), q="x")
    assert out.prev_cursor == "2026-01-01:1"
    assert out.next_cursor is None


async def test_search_uses_batched_enrichment(monkeypatch) -> None:
    """Labels, edited-originals, and match state come from the batch maps."""

    class _Override:
        def __init__(self) -> None:
            self.original_amount = Decimal("-5.00")
            self.original_date = date(2026, 1, 1)
            self.original_payee = "Orig"
            self.original_memo = None
            self.original_check_num = None
            self.original_fitid = "f-1"

    edited = LedgerEntry(
        id=7,
        account_id=1,
        date=date(2026, 1, 7),
        amount=Decimal("-5.00"),
        payee="P",
        memo=None,
        check_num=None,
        kind=EntryKind.MANUAL,
        source=EntrySource.IMPORTED,
    )

    async def fake_accounts(_s):
        return [_account(account_id=1)]

    async def fake_search(_s, **kw) -> LedgerSearch:
        return LedgerSearch(
            entries=[edited],
            total_matches=1,
            total_sum=Decimal("-5.00"),
            has_older=False,
            has_newer=False,
        )

    async def fake_overrides(_s, _ids):
        return {7: _Override()}

    async def fake_labels_many(_s, _ids):

        return {7: Label(id=3, name="dining", color="#2563eb", spending_visible=True)}

    async def fake_accepted(_s, _ids):
        return {7}

    monkeypatch.setattr(ledger_search.repo, "list_accounts", fake_accounts)
    monkeypatch.setattr(ledger_search.repo, "search_ledger", fake_search)
    monkeypatch.setattr(ledger_search.repo, "get_overrides", fake_overrides)
    monkeypatch.setattr(ledger_search.repo, "list_entry_labels_many", fake_labels_many)
    monkeypatch.setattr(ledger_search.repo, "accepted_link_entry_ids", fake_accepted)

    out = await ledger_search.search_ledger(_Session(), q="x")
    (match,) = out.entries
    # Edited-imported source via the batched override snapshot.
    assert match.source == "imported"
    assert match.status == "imported_edited"
    assert match.original_payee == "Orig"
    # Accepted link via the batched set => matched.
    assert match.match_state == "matched"
    assert match.label is not None
    assert match.label.name == "dining"


# ---- escaping ----------------------------------------------------------------


def test_like_escape_escapes_wildcards_and_backslash() -> None:
    assert _like_escape("50%") == "50\\%"
    assert _like_escape("a_b") == "a\\_b"
    assert _like_escape(r"c\d") == r"c\\d"
    assert _like_escape("plain") == "plain"
