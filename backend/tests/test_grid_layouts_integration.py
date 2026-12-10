"""Saved grid layouts against a real database file (story #0437).

The API and repository run against the suite's disposable ``*.test.db``; the
per-file test builds two more disposable files beside it, because what is being
shown is that each file keeps its own layouts.
"""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest
from conftest import delete_tables
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.config as config_module
from app import grid_layouts
from app import repositories as repo
from app.db import SessionFactory
from app.main import app
from app.models import Base

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("MIDINERO_DATABASE_URL"),
        reason="MIDINERO_DATABASE_URL not set",
    ),
]

READ_ONLY = {"X-Tailscale-User-LoginName": "guest@example.com"}


@pytest.fixture(autouse=True)
async def _clean_db(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.db import engine

    monkeypatch.setattr(
        config_module.settings, "identity_roles", "guest@example.com=ReadOnly"
    )
    async with SessionFactory() as session:
        await delete_tables(session, ("grid_layouts",))
        await session.commit()
    await engine.dispose()
    yield
    async with SessionFactory() as session:
        await delete_tables(session, ("grid_layouts",))
        await session.commit()
    await engine.dispose()


@pytest.fixture
async def client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_no_saved_layout_reads_as_empty(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/settings/grid-layouts")
    assert response.status_code == 200
    assert response.json() == {"layouts": {}}


async def test_replace_read_and_reset_one_grid(client: httpx.AsyncClient) -> None:
    layout = {
        "order": ["amount", "date", "amount"],
        "hidden": ["check"],
        "widths": {"payee": 312.4, "date": 3, "memo": 99999},
    }
    saved = await client.put("/api/settings/grid-layouts/ledger", json=layout)
    assert saved.status_code == 200
    body = saved.json()
    assert body["order"] == ["amount", "date"]
    assert body["hidden"] == ["check"]
    assert body["widths"] == {
        "payee": 312,
        "date": grid_layouts.MIN_COLUMN_WIDTH,
        "memo": grid_layouts.MAX_COLUMN_WIDTH,
    }
    assert body["updated_at"]

    await client.put("/api/settings/grid-layouts/bills", json={"hidden": ["type"]})
    every = (await client.get("/api/settings/grid-layouts")).json()["layouts"]
    assert set(every) == {"ledger", "bills"}
    assert every["bills"] == {
        "order": [],
        "hidden": ["type"],
        "widths": {},
        "updated_at": every["bills"]["updated_at"],
    }

    # Replace, not merge: the second write is the whole layout.
    await client.put("/api/settings/grid-layouts/ledger", json={"order": ["date"]})
    every = (await client.get("/api/settings/grid-layouts")).json()["layouts"]
    assert every["ledger"]["order"] == ["date"]
    assert every["ledger"]["hidden"] == []
    assert every["ledger"]["widths"] == {}

    reset = await client.delete("/api/settings/grid-layouts/ledger")
    assert reset.status_code == 204
    every = (await client.get("/api/settings/grid-layouts")).json()["layouts"]
    assert set(every) == {"bills"}
    # Resetting a grid with no saved layout is not an error.
    assert (await client.delete("/api/settings/grid-layouts/ledger")).status_code == 204


@pytest.mark.parametrize(
    ("grid", "payload"),
    [
        ("not-a-grid", {}),
        ("ledger", {"order": "date"}),
        ("ledger", {"order": ["Not An Id"]}),
        ("ledger", {"widths": {"date": "wide"}}),
        ("ledger", {"widths": {"date": True}}),
        ("ledger", {"colour": "red"}),
        ("ledger", {"order": [f"c{i}" for i in range(65)]}),
    ],
)
async def test_a_bad_layout_is_refused_and_changes_nothing(
    client: httpx.AsyncClient, grid: str, payload: dict[str, object]
) -> None:
    response = await client.put(f"/api/settings/grid-layouts/{grid}", json=payload)
    assert response.status_code == 422
    assert (await client.get("/api/settings/grid-layouts")).json() == {"layouts": {}}


async def test_unknown_grid_cannot_be_reset(client: httpx.AsyncClient) -> None:
    assert (await client.delete("/api/settings/grid-layouts/nope")).status_code == 422


async def test_both_roles_may_save_and_reset(client: httpx.AsyncClient) -> None:
    saved = await client.put(
        "/api/settings/grid-layouts/forecast",
        json={"hidden": ["account"]},
        headers=READ_ONLY,
    )
    assert saved.status_code == 200
    assert (await client.get("/api/settings/grid-layouts", headers=READ_ONLY)).json()[
        "layouts"
    ]["forecast"]["hidden"] == ["account"]
    reset = await client.delete(
        "/api/settings/grid-layouts/forecast", headers=READ_ONLY
    )
    assert reset.status_code == 204


async def test_the_repository_refuses_what_the_api_would(tmp_path: Path) -> None:
    async with SessionFactory() as session:
        with pytest.raises(grid_layouts.GridLayoutError):
            await repo.put_grid_layout(session, "nope", {})
        with pytest.raises(grid_layouts.GridLayoutError):
            await repo.put_grid_layout(session, "ledger", {"widths": {"x": "y"}})
        assert await repo.list_grid_layouts(session) == {}


async def test_each_database_file_keeps_its_own_layouts(tmp_path: Path) -> None:
    """Switching files switches layouts; switching back restores the first."""

    async def open_file(name: str):
        path = tmp_path / name
        assert path.name.endswith(".test.db")
        engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        return engine, async_sessionmaker(engine, expire_on_commit=False)

    first_engine, first = await open_file("first.test.db")
    second_engine, second = await open_file("second.test.db")
    try:
        async with first() as session:
            await repo.put_grid_layout(session, "ledger", {"hidden": ["check"]})
            await session.commit()
        async with second() as session:
            assert await repo.list_grid_layouts(session) == {}
            await repo.put_grid_layout(session, "ledger", {"order": ["amount"]})
            await session.commit()
        async with first() as session:
            layouts = await repo.list_grid_layouts(session)
            assert layouts["ledger"].layout == {
                "order": [],
                "hidden": ["check"],
                "widths": {},
            }
    finally:
        await first_engine.dispose()
        await second_engine.dispose()
