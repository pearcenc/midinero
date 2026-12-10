"""DB-free unit tests for the import-from-MS-Money service layer (Phase 4).

These drive :func:`app.services.preview_money_import` and
:func:`app.services.commit_money_import` with the repositories and
:func:`app.services._prepare_recurring` monkeypatched (no database), matching the
pattern in ``test_services_recurring.py``. They pin the orchestration: preview
builds the per-account summary with automatic create-vs-reuse and caches a
short-lived parse id; commit consumes the parse, resolves each Money account to
an existing same-named app account or creates one automatically (no
client-supplied mapping), then creates a series per row.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app import services
from app.importmoney import MoneyParse, MoneyPosting, MoneySeriesRow
from app.models import Account, AccountKind

pytestmark = pytest.mark.usefixtures("no_overrides")


class _Session:
    async def rollback(self) -> None:
        pass

    async def commit(self) -> None:
        pass

    async def flush(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _money_record_repositories(monkeypatch):
    async def get_record(_session):
        return None

    async def claim(_session, _filename):
        return SimpleNamespace(summary=None)

    monkeypatch.setattr(services.repo, "get_money_import_record", get_record)
    monkeypatch.setattr(services.repo, "claim_money_import", claim)


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    services._MONEY_PARSE_CACHE.clear()
    yield
    services._MONEY_PARSE_CACHE.clear()


def _series(account_name: str = "Checking") -> list[MoneySeriesRow]:
    return [
        MoneySeriesRow(
            kind="bill",
            payee="Acme Power",
            amount="123.45",
            frequency="monthly",
            frequency_label="Monthly",
            next_due=date(2026, 9, 1),
            last_posted=date(2026, 8, 1),
            long_unpaid=False,
            money_account=account_name,
        ),
        MoneySeriesRow(
            kind="deposit",
            payee="Payroll",
            amount="2500.00",
            frequency="biweekly",
            frequency_label="Every other week",
            next_due=date(2026, 9, 4),
            last_posted=date(2026, 8, 21),
            long_unpaid=False,
            money_account=account_name,
        ),
    ]


def _bank_account(name: str, account_id: int) -> Account:
    return Account(
        id=account_id,
        name=name,
        kind=AccountKind.CHECKING,
        opening_balance=Decimal("0"),
    )


def _parse() -> MoneyParse:
    """The ``parse_money_all`` result for the mocked tests: series + no postings."""
    return MoneyParse(series=_series(), postings=[])


async def test_preview_builds_accounts_and_caches(monkeypatch) -> None:
    monkeypatch.setattr(
        services.importmoney, "parse_money_all", lambda _d, _p: _parse()
    )

    async def fake_get_account_named(_session, _name):
        return None

    monkeypatch.setattr(services.repo, "get_account_named", fake_get_account_named)

    out = await services.preview_money_import(_Session(), b"mny", "secret")
    assert out.bill_count == 1
    assert out.deposit_count == 1
    assert out.register_count == 0
    assert out.series[0].payee == "Acme Power"
    assert out.accounts[0].name == "Checking"
    assert out.accounts[0].bill_count == 1
    assert out.accounts[0].deposit_count == 1
    assert out.accounts[0].posting_count == 0
    # No same-named app account -> the automatic mapping will create one.
    assert out.accounts[0].reused_account_id is None
    # The normalized parse (series + postings + per-account openings) is cached
    # under a short-lived id for the commit step.
    assert services._MONEY_PARSE_CACHE[out.parse_id].series == _parse().series


async def test_preview_reports_reuse_when_same_named_account_exists(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        services.importmoney, "parse_money_all", lambda _d, _p: _parse()
    )

    async def fake_get_account_named(_session, _name):
        return _bank_account("Checking", 5)

    monkeypatch.setattr(services.repo, "get_account_named", fake_get_account_named)

    out = await services.preview_money_import(_Session(), b"mny", "secret")
    assert out.accounts[0].reused_account_id == 5


async def test_commit_creates_missing_accounts_and_one_series_per_row(
    monkeypatch,
) -> None:
    services._MONEY_PARSE_CACHE["pid"] = _parse()
    created: list[dict] = []
    created_accounts: list[str] = []

    async def fake_get_account_named(_session, _name):
        return None

    monkeypatch.setattr(services.repo, "get_account_named", fake_get_account_named)

    async def fake_create_account(_session, *, name, kind, institution_name, **kw):
        created_accounts.append(name)
        return _bank_account(name, 1)

    monkeypatch.setattr(services.repo, "create_account", fake_create_account)

    async def fake_ensure_payee(_session, _name):
        return type("P", (), {"id": 7})()

    monkeypatch.setattr(services, "ensure_payee", fake_ensure_payee)

    async def fake_create_recurring(_session, **kw) -> None:
        created.append(kw)

    monkeypatch.setattr(services, "_prepare_recurring", fake_create_recurring)

    async def fake_get_by_natural_key(_session, **kw):
        return None

    monkeypatch.setattr(
        services.repo, "get_recurring_by_natural_key", fake_get_by_natural_key
    )

    out = await services.commit_money_import(_Session(), "pid")
    assert out.created_count == 2
    assert created_accounts == ["Checking"]
    assert created[0]["kind"] == "bill"
    assert created[0]["account_id"] == 1
    assert created[0]["amount"] == "123.45"
    assert created[0]["next_date"] == date(2026, 9, 1)
    assert created[1]["kind"] == "deposit"
    assert created[1]["next_date"] == date(2026, 9, 4)
    assert all(c["payee_id"] == 7 for c in created)
    # The account was created, and reported as new in the response.
    assert out.accounts[0].created is True
    assert out.accounts[0].created_count == 2
    # The parse is consumed on commit (one-shot).
    assert "pid" not in services._MONEY_PARSE_CACHE


async def test_commit_reuses_existing_same_named_account(monkeypatch) -> None:
    services._MONEY_PARSE_CACHE["pid"] = _parse()
    created: list[dict] = []
    created_accounts: list[str] = []

    async def fake_get_account_named(_session, _name):
        return _bank_account("Checking", 9)

    monkeypatch.setattr(services.repo, "get_account_named", fake_get_account_named)

    async def fake_create_account(_session, **kw):
        created_accounts.append(kw["name"])
        return _bank_account(kw["name"], 1)

    monkeypatch.setattr(services.repo, "create_account", fake_create_account)

    async def fake_ensure_payee(_session, _name):
        return type("P", (), {"id": 7})()

    monkeypatch.setattr(services, "ensure_payee", fake_ensure_payee)

    async def fake_create_recurring(_session, **kw) -> None:
        created.append(kw)

    monkeypatch.setattr(services, "_prepare_recurring", fake_create_recurring)

    async def fake_get_by_natural_key(_session, **kw):
        return None

    monkeypatch.setattr(
        services.repo, "get_recurring_by_natural_key", fake_get_by_natural_key
    )

    out = await services.commit_money_import(_Session(), "pid")
    assert created_accounts == []
    assert all(c["account_id"] == 9 for c in created)
    assert out.accounts[0].created is False
    assert out.accounts[0].account_id == 9


async def test_commit_anchors_created_account_openings(monkeypatch) -> None:
    """A money import sets a newly created account's opening_balance from the
    file's ``ACCT.amtOpen`` (issue #0019)."""
    services._MONEY_PARSE_CACHE["pid"] = (_series(), [], {"Checking": "1500.00"})
    created: list[dict] = []

    async def fake_get_account_named(_s, _name):
        return None

    monkeypatch.setattr(services.repo, "get_account_named", fake_get_account_named)

    async def fake_create_account(
        _session, *, name, kind, institution_name, opening_balance, **kw
    ):
        created.append({"name": name, "opening_balance": opening_balance})
        acct = _bank_account(name, 7)
        acct.opening_balance = opening_balance
        return acct

    monkeypatch.setattr(services.repo, "create_account", fake_create_account)

    async def fake_ensure_payee(_s, _name):
        return type("P", (), {"id": 1})()

    monkeypatch.setattr(services, "ensure_payee", fake_ensure_payee)

    async def fake_create_recurring(_session, **kw) -> None:
        pass

    monkeypatch.setattr(services, "_prepare_recurring", fake_create_recurring)

    async def fake_get_by_natural_key(_session, **kw):
        return None

    monkeypatch.setattr(
        services.repo, "get_recurring_by_natural_key", fake_get_by_natural_key
    )

    out = await services.commit_money_import(_Session(), "pid")
    assert created == [{"name": "Checking", "opening_balance": Decimal("1500.00")}]
    # The account is reported created, anchored at the file's opening balance.
    assert out.accounts[0].created is True


async def test_commit_anchors_existing_account_opening(
    monkeypatch,
) -> None:
    """The initial import anchors the resolved account at the file's opening."""
    existing = _bank_account("Checking", 9)
    existing.opening_balance = Decimal("0")
    updates: list[dict] = []

    async def fake_get_account_named(_s, _name):
        return existing

    monkeypatch.setattr(services.repo, "get_account_named", fake_get_account_named)

    async def fake_update_account(_session, account, updates_dict):
        updates.append(dict(updates_dict))
        if "opening_balance" in updates_dict:
            account.opening_balance = updates_dict["opening_balance"]
        return account

    monkeypatch.setattr(services.repo, "update_account", fake_update_account)

    async def fake_ensure_payee(_s, _name):
        return type("P", (), {"id": 1})()

    monkeypatch.setattr(services, "ensure_payee", fake_ensure_payee)

    async def fake_create_recurring(_session, **kw) -> None:
        pass

    monkeypatch.setattr(services, "_prepare_recurring", fake_create_recurring)

    async def fake_get_by_natural_key(_session, **kw):
        return None

    monkeypatch.setattr(
        services.repo, "get_recurring_by_natural_key", fake_get_by_natural_key
    )

    services._MONEY_PARSE_CACHE["pid"] = (_series(), [], {"Checking": "1500.00"})
    out = await services.commit_money_import(_Session(), "pid")
    assert updates == [{"opening_balance": Decimal("1500.00")}]
    assert existing.opening_balance == Decimal("1500.00")
    assert out.accounts[0].created is False


async def test_commit_missing_parse_raises_lookup_error() -> None:
    with pytest.raises(LookupError):
        await services.commit_money_import(_Session(), "nonexistent")


# --- posted-register import (issue #0013) -------------------------------------


def _postings() -> list[MoneyPosting]:
    return [
        MoneyPosting(
            money_account="Checking",
            payee="Acme Power",
            memo=None,
            amount="-123.45",
            date=date(2026, 7, 1),
            fitid="mny:1",
            check_num=None,
        ),
        MoneyPosting(
            money_account="Checking",
            payee="Payroll",
            memo=None,
            amount="2500.00",
            date=date(2026, 7, 2),
            fitid="mny:2",
            check_num=None,
        ),
    ]


async def test_preview_surfaces_register_counts(monkeypatch) -> None:
    """The wizard preview reports the total + per-account posting history."""

    def fake_parse(_d, _p) -> MoneyParse:
        return MoneyParse(series=_series(), postings=_postings())

    monkeypatch.setattr(services.importmoney, "parse_money_all", fake_parse)

    async def fake_get_account_named(_session, _name):
        return None

    monkeypatch.setattr(services.repo, "get_account_named", fake_get_account_named)

    out = await services.preview_money_import(_Session(), b"mny", "secret")
    assert out.register_count == 2
    assert out.accounts[0].posting_count == 2


async def test_commit_imports_all_postings(monkeypatch) -> None:
    """A Money commit writes the complete posted register."""
    services._MONEY_PARSE_CACHE["pid"] = (_series(), _postings(), {})

    async def fake_get_account_named(_s, _name):
        return _bank_account("Checking", 9)

    monkeypatch.setattr(services.repo, "get_account_named", fake_get_account_named)

    async def fake_ensure_payee(_s, _name):
        return type("P", (), {"id": 7})()

    monkeypatch.setattr(services, "ensure_payee", fake_ensure_payee)

    async def fake_create_recurring(_session, **kw):
        return type("R", (), {"id": 1, "kind": kw["kind"]})()

    monkeypatch.setattr(services, "_prepare_recurring", fake_create_recurring)

    async def fake_get_by_natural_key(_session, **kw):
        return None

    monkeypatch.setattr(
        services.repo, "get_recurring_by_natural_key", fake_get_by_natural_key
    )

    existing_fitids: set[str] = set()
    inserted: list[tuple] = []

    async def fake_get_existing_fitids(_s, _account_id):
        return set(existing_fitids)

    monkeypatch.setattr(services.repo, "get_existing_fitids", fake_get_existing_fitids)

    batch_ids: list[int] = []

    async def fake_create_import_batch(_s, *, source):
        assert source == "money"
        batch_ids.append(len(batch_ids) + 1)
        return type("Batch", (), {"id": batch_ids[-1]})()

    monkeypatch.setattr(services.repo, "create_import_batch", fake_create_import_batch)

    async def fake_create_import(_s, **kwargs):
        assert kwargs["batch_id"] == batch_ids[-1]
        return type("Import", (), {"id": 20})()

    monkeypatch.setattr(services.repo, "create_import", fake_create_import)

    async def fake_insert_money_entries(_s, account_id, import_id, rows):
        assert import_id == 20
        for r in rows:
            inserted.append(r)
            existing_fitids.add(r[0])
        return [
            type(
                "E",
                (),
                {
                    "id": i,
                    "account_id": account_id,
                    "fitid": r[0],
                    "amount": r[2],
                    "payee": r[3],
                    "label_id": None,
                },
            )
            for i, r in enumerate(rows)
        ]

    monkeypatch.setattr(
        services.repo, "insert_money_entries", fake_insert_money_entries
    )

    async def fake_list_labelled_payees(_session):
        return []

    monkeypatch.setattr(
        services.repo, "list_labelled_payees", fake_list_labelled_payees
    )

    proposed: list = []

    async def fake_propose(_s, _account_id, entries):
        proposed.extend(entries)

    monkeypatch.setattr(services, "propose_links_for_entries", fake_propose)

    out = await services.commit_money_import(_Session(), "pid")
    assert out.ledger_entries_inserted == 2
    assert out.accounts[0].ledger_inserted_count == 2
    assert sorted(existing_fitids) == ["mny:1", "mny:2"]
    assert sorted(r[0] for r in inserted) == ["mny:1", "mny:2"]
    # A Money import proposes NO auto match (issue #0015): every historical
    # posting is imported as-is, and matching stays an explicit manual action.
    assert proposed == []
