"""Integration tests for MS Money source-label mapping."""

from __future__ import annotations

from datetime import date

import httpx
import pytest
from conftest import delete_tables
from sqlalchemy import select

from app import services
from app.db import Base, SessionFactory
from app.importmoney import MoneyParse, MoneyPosting
from app.main import app
from app.models import Label, LedgerEntry


@pytest.fixture
async def clean_money_db():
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


@pytest.mark.integration
@pytest.mark.parametrize(
    ("mapping", "expected"),
    [
        (
            {
                "category:Category:Child": "Label C",
                "classification1:Project": "Label 1",
            },
            "Label C",
        ),
        (
            {
                "category:Category:Child": None,
                "classification1:Project": "Label 1",
                "classification2:Region": "Label 2",
            },
            "Label 1",
        ),
        ({"classification2:Region": "Label 2"}, "Label 2"),
        ({}, None),
    ],
)
async def test_synthetic_source_mapping_contract(clean_money_db, mapping, expected):
    services._MONEY_PARSE_CACHE["synthetic"] = MoneyParse(
        series=[],
        postings=[
            MoneyPosting(
                money_account="Checking",
                payee="Synthetic Vendor",
                memo=None,
                amount="-12.34",
                date=date(2026, 10, 1),
                fitid="mny:synthetic",
                check_num=None,
                source_labels={
                    "category": "Category:Child",
                    "classification1": "Project",
                    "classification2": "Region",
                },
                category_parts=("Category", "Child"),
            )
        ],
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        result = await client.post(
            "/api/import-money/commit",
            json={"parse_id": "synthetic", "label_mapping": mapping},
        )
        result.raise_for_status()
    async with SessionFactory() as session:
        name = await session.scalar(
            select(Label.name)
            .join(LedgerEntry, LedgerEntry.label_id == Label.id)
            .where(LedgerEntry.fitid == "mny:synthetic")
        )
        assert name == expected


@pytest.mark.integration
@pytest.mark.parametrize(
    "mapping", [{"category:unknown": "Label"}, {"category:Category": "   "}]
)
async def test_invalid_source_mapping_refuses_before_writes(clean_money_db, mapping):
    services._MONEY_PARSE_CACHE["invalid"] = MoneyParse(
        series=[],
        postings=[
            MoneyPosting(
                money_account="Checking",
                payee="Synthetic Vendor",
                memo=None,
                amount="-12.34",
                date=date(2026, 10, 1),
                fitid="mny:synthetic",
                check_num=None,
                source_labels={"category": "Category"},
            )
        ],
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        result = await client.post(
            "/api/import-money/commit",
            json={"parse_id": "invalid", "label_mapping": mapping},
        )
        assert result.status_code == 400
    async with SessionFactory() as session:
        assert await session.scalar(select(LedgerEntry.id)) is None
        assert await session.scalar(select(Label.id)) is None


@pytest.mark.integration
async def test_category_named_none_does_not_label_missing_dimensions(clean_money_db):
    services._MONEY_PARSE_CACHE["none-name"] = MoneyParse(
        series=[],
        postings=[
            MoneyPosting(
                money_account="Checking",
                payee="Synthetic Vendor",
                memo=None,
                amount="-12.34",
                date=date(2026, 10, 1),
                fitid=f"mny:{index}",
                check_num=None,
                source_labels=sources,
            )
            for index, sources in enumerate([{"category": "None"}, {}])
        ],
    )
    async with SessionFactory() as session:
        await services.commit_money_import(
            session, "none-name", label_mapping={"category:None": "Named None"}
        )
        rows = (
            await session.execute(
                select(LedgerEntry.fitid, Label.name).outerjoin(
                    Label, LedgerEntry.label_id == Label.id
                )
            )
        ).all()
        assert dict(rows) == {"mny:0": "Named None", "mny:1": None}


@pytest.mark.integration
async def test_native_category_defaults_preview_persistence_and_reimport(
    clean_money_db, monkeypatch
):
    from app import importmoney

    paths = [
        ("EXPENSE", "Food", "Groceries"),
        ("EXPENSE", "Food", "Groceries"),
        ("INCOME", "Work", "Groceries"),
        ("EXPENSE", "Home & Garden", "Repairs: tools"),
        ("EXPENSE", "Travel"),
        (),
    ]
    parsed = MoneyParse(
        series=[],
        postings=[
            MoneyPosting(
                "Checking",
                "Synthetic Vendor",
                None,
                "-12.34",
                date(2026, 10, 1),
                f"mny:native-{i}",
                None,
                source_labels={
                    **({"category": ":".join(path)} if path else {}),
                    "classification1": "Project:Other",
                },
                category_parts=path,
            )
            for i, path in enumerate(paths)
        ],
    )
    monkeypatch.setattr(importmoney, "parse_money_all", lambda *_: parsed)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        existing = await client.post("/api/labels", json={"name": "food-groceries"})
        existing.raise_for_status()

        async def preview():
            result = await client.post(
                "/api/import-money/parse",
                files={"file": ("synthetic.mny", b"x")},
                data={"password": "synthetic"},
            )
            result.raise_for_status()
            return result.json()

        previewed = await preview()
        assert (
            previewed["label_defaults"]["category:EXPENSE:Food:Groceries"]
            == "Food-Groceries"
        )
        assert previewed["label_conflicts"] == []
        result = await client.post(
            "/api/import-money/commit", json={"parse_id": previewed["parse_id"]}
        )
        result.raise_for_status()
        assert result.json()["ledger_entries_inserted"] == 6
        async with SessionFactory() as session:
            rows = dict(
                (
                    await session.execute(
                        select(LedgerEntry.fitid, Label.name).outerjoin(
                            Label, Label.id == LedgerEntry.label_id
                        )
                    )
                ).all()
            )
            assert list(rows.values()) == [
                "food-groceries",
                "food-groceries",
                "Work-Groceries",
                "Home & Garden-Repairs: tools",
                "Travel",
                None,
            ]
            assert len(list(await session.scalars(select(Label)))) == 4
            entry = await session.scalar(
                select(LedgerEntry).where(LedgerEntry.fitid == "mny:native-0")
            )
            manual = await services.ensure_label(session, "Manual")
            entry.label_id = manual.id
            await session.commit()
        # A later upload is refused, preserving the user's edited labels.
        refused = await client.post(
            "/api/import-money/parse",
            files={"file": ("again.mny", b"x")},
            data={"password": "synthetic"},
        )
        assert refused.status_code == 409
        async with SessionFactory() as session:
            assert (
                await session.scalar(select(Label.id).where(Label.name == "New-Unused"))
                is None
            )
            assert (
                await session.scalar(
                    select(Label.name)
                    .join(LedgerEntry)
                    .where(LedgerEntry.fitid == "mny:native-0")
                )
                == "Manual"
            )


@pytest.mark.integration
@pytest.mark.parametrize(
    "paths",
    [
        [("Food", "A-B"), ("Food-A", "B")],
        [("EXPENSE", "Food", "Groceries"), ("INCOME", "Food", "Groceries")],
        [("Food", "Groceries", "Extra")],
        [("Food-Groceries",), ("food", "groceries")],
    ],
)
@pytest.mark.parametrize("resolution", ["rename", "merge", "skip"])
async def test_ambiguous_native_categories_require_explicit_resolution(
    clean_money_db, paths, resolution
):
    services._MONEY_PARSE_CACHE["ambiguous"] = MoneyParse(
        series=[],
        postings=[
            MoneyPosting(
                "Checking",
                "Vendor",
                None,
                "-1",
                date(2026, 10, 1),
                f"mny:{i}",
                None,
                source_labels={"category": ":".join(path)},
                category_parts=path,
            )
            for i, path in enumerate(paths)
        ],
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        refused = await client.post(
            "/api/import-money/commit", json={"parse_id": "ambiguous"}
        )
        assert refused.status_code == 400
        async with SessionFactory() as session:
            assert await session.scalar(select(Label.id)) is None
            assert await session.scalar(select(LedgerEntry.id)) is None
        resolved = await client.post(
            "/api/import-money/commit",
            json={
                "parse_id": "ambiguous",
                "label_mapping": {
                    "category:" + ":".join(path): (
                        None
                        if resolution == "skip"
                        else "Combined"
                        if resolution == "merge"
                        else f"Chosen {i}"
                    )
                    for i, path in enumerate(paths)
                },
            },
        )
        resolved.raise_for_status()


@pytest.mark.integration
async def test_missing_native_category_does_not_infer_from_payee_history(
    clean_money_db,
):
    def parsed(start, path):
        return MoneyParse(
            series=[],
            postings=[
                MoneyPosting(
                    "Checking",
                    "Synthetic Vendor",
                    None,
                    "-1",
                    date(2026, 10, 1),
                    f"mny:{i}",
                    None,
                    source_labels={"category": ":".join(path)} if path else {},
                    category_parts=path,
                )
                for i in range(start, start + 2)
            ],
        )

    async with SessionFactory() as session:
        history = parsed(0, ("Food", "Groceries"))
        history.postings.extend(parsed(2, ()).postings)
        services._MONEY_PARSE_CACHE["history"] = history
        await services.commit_money_import(session, "history")
        labels = dict(
            (
                await session.execute(select(LedgerEntry.fitid, LedgerEntry.label_id))
            ).all()
        )
        assert labels["mny:0"] is not None and labels["mny:0"] == labels["mny:1"]
        assert labels["mny:2"] is None and labels["mny:3"] is None
