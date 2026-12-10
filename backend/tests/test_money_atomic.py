"""Money imports roll back every row and remain retryable (#0459)."""

from datetime import date

import pytest
from conftest import delete_tables
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from app import services
from app.db import Base, SessionFactory
from app.importmoney import MoneyParse, MoneyPosting, MoneySeriesRow
from app.models import Account, AccountKind

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean_database():
    async def clear():
        async with SessionFactory() as session:
            await delete_tables(session, Base.metadata.tables)
            await session.commit()
        services._MONEY_PARSE_CACHE.clear()

    await clear()
    try:
        yield
    finally:
        await clear()


async def snapshot():
    async with SessionFactory() as session:
        return {
            table.name: [
                tuple(row) for row in (await session.execute(select(table))).all()
            ]
            for table in Base.metadata.sorted_tables
        }


@pytest.mark.parametrize("failure", ["postings", "labels", "commit", "cancel", "sql"])
@pytest.mark.parametrize("existing_account", [False, True])
async def test_atomic_failure_and_retry(monkeypatch, failure, existing_account):
    import asyncio

    parsed = MoneyParse(
        series=[
            MoneySeriesRow(
                kind="bill",
                payee="Synthetic Utility",
                amount="12.34",
                frequency="monthly",
                frequency_label="Monthly",
                next_due=date(2026, 12, 1),
                last_posted=None,
                long_unpaid=False,
                money_account="Atomic checking",
            )
        ],
        postings=[
            MoneyPosting(
                money_account="Atomic checking",
                payee="Synthetic Utility",
                memo=None,
                amount="-12.34",
                date=date(2026, 11, 1),
                fitid="mny:atomic",
                check_num=None,
                source_labels={"category": "Utilities"},
                category_parts=("Utilities",),
            )
        ],
    )
    services._MONEY_PARSE_CACHE["atomic"] = parsed
    if existing_account:
        async with SessionFactory() as setup:
            setup.add(
                Account(
                    name="Atomic checking",
                    kind=AccountKind.CHECKING,
                    opening_balance=123,
                )
            )
            await setup.commit()
    before = await snapshot()
    async with SessionFactory() as session:

        async def fail(*args, **kwargs):
            if failure == "cancel":
                raise asyncio.CancelledError()
            if failure == "sql":
                await session.execute(
                    text("INSERT INTO nonexistent_atomic_table VALUES (1)")
                )
            raise RuntimeError("injected failure")

        with monkeypatch.context() as patch:
            if failure == "commit":
                patch.setattr(session, "commit", fail)
            else:
                target = (
                    "insert_money_entries"
                    if failure == "postings"
                    else "set_entry_label_assignments"
                )
                patch.setattr(services.repo, target, fail)
            error = (
                asyncio.CancelledError
                if failure == "cancel"
                else OperationalError
                if failure == "sql"
                else RuntimeError
            )
            with pytest.raises(error):
                await services.commit_money_import(session, "atomic")
        assert await snapshot() == before
        assert services._MONEY_PARSE_CACHE["atomic"] is parsed
        result = await services.commit_money_import(session, "atomic")
        assert result.created_count == 1
        assert result.ledger_entries_inserted == 1
        assert "atomic" not in services._MONEY_PARSE_CACHE
    assert await snapshot() != before


@pytest.mark.parametrize("same_preview", [True, False])
async def test_only_one_concurrent_commit_succeeds(monkeypatch, same_preview):
    import asyncio

    both_entered = asyncio.Event()
    count = 0
    claim = services.repo.claim_money_import

    async def overlapping_claim(*args, **kwargs):
        nonlocal count
        count += 1
        if count == 2:
            both_entered.set()
        await asyncio.wait_for(both_entered.wait(), timeout=5)
        return await claim(*args, **kwargs)

    monkeypatch.setattr(services.repo, "claim_money_import", overlapping_claim)
    for key in ("first", "second"):
        services._MONEY_PARSE_CACHE[key] = MoneyParse(
            series=[],
            filename=f"{key}.mny",
            postings=[
                MoneyPosting(
                    money_account=key,
                    payee="Synthetic store",
                    memo=None,
                    amount="-1.00",
                    date=date(2026, 11, 1),
                    fitid=f"mny:{key}",
                    check_num=None,
                )
            ],
        )
    async with SessionFactory() as first, SessionFactory() as second:
        results = await asyncio.gather(
            services.commit_money_import(first, "first"),
            services.commit_money_import(second, "first" if same_preview else "second"),
            return_exceptions=True,
        )
    assert sum(not isinstance(result, BaseException) for result in results) == 1
    assert (
        sum(isinstance(result, services.MoneyAlreadyImported) for result in results)
        == 1
    )
    async with SessionFactory() as session:
        status = await services.money_import_status(session)
        assert status.imported
        assert status.filename in {"first.mny", "second.mny"}
        assert status.summary is not None
        assert status.summary.ledger_entries_inserted == 1
        assert len(status.summary.accounts) == 1
        accounts = list(await session.scalars(select(Account.name)))
        assert accounts == [status.filename.removesuffix(".mny")]
