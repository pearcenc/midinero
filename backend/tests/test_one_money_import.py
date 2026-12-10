"""The per-file Money import record gates uploads and survives deletion (#0460)."""

from datetime import date

import httpx
import pytest
from conftest import delete_tables
from sqlalchemy.exc import IntegrityError

from app import importmoney, services
from app.db import Base, SessionFactory
from app.importmoney import MoneyParse, MoneyPosting
from app.main import app
from app.models import MoneyImportRecord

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


@pytest.mark.parametrize(
    "filename", ["synthetic.mny", r"C:\fakepath\synthetic.mny", "/tmp/synthetic.mny"]
)
async def test_status_and_upload_refusal_before_body_read(monkeypatch, filename):
    calls = []

    def parse(data, password):
        calls.append((data, password))
        return MoneyParse(
            series=[],
            postings=[
                MoneyPosting(
                    money_account="Synthetic checking",
                    payee="Synthetic store",
                    memo=None,
                    amount="-12.00",
                    date=date(2026, 11, 1),
                    fitid="mny:once",
                    check_num=None,
                )
            ],
        )

    monkeypatch.setattr(importmoney, "parse_money_all", parse)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/api/import-money/status")).json()[
            "imported"
        ] is False
        parsed = await client.post(
            "/api/import-money/parse",
            files={"file": (filename, b"fixture")},
            data={"password": "synthetic-password"},
        )
        assert parsed.status_code == 200
        result = await client.post(
            "/api/import-money/commit", json={"parse_id": parsed.json()["parse_id"]}
        )
        assert result.status_code == 200
        assert "override_conflicts" not in result.json()
        status = (await client.get("/api/import-money/status")).json()
        assert status["imported"] is True
        assert status["filename"] == "synthetic.mny"
        assert status["imported_at"]
        assert status["summary"] == result.json()
        assert "synthetic-password" not in str(status)

        received = False

        async def unread_body():
            nonlocal received
            received = True
            yield b"invalid multipart that must never be read"

        refused = await client.post(
            "/api/import-money/parse",
            content=unread_body(),
            headers={"Content-Type": "multipart/form-data; boundary=invalid"},
        )
        assert refused.status_code == 409
        assert refused.json()["detail"]["code"] == "money_already_imported"
        assert not received
        assert len(calls) == 1
        refused = await client.post(
            "/api/import-money/commit", json={"parse_id": "missing"}
        )
        assert refused.status_code == 409
        assert refused.json()["detail"]["code"] == "money_already_imported"

        # Deleting imported financial rows does not grant another import.
        async with SessionFactory() as session:
            await delete_tables(
                session, ("accounts", "imports", "import_batches", "ledger_entries")
            )
            await session.commit()
        assert (await client.get("/api/import-money/status")).json() == status
        assert (
            await client.post("/api/import-money/commit", json={"parse_id": "missing"})
        ).status_code == 409


async def test_schema_rejects_a_second_singleton_id():
    async with SessionFactory() as session:
        session.add(MoneyImportRecord(id=2))
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()


async def test_read_only_can_read_status_but_cannot_import(monkeypatch):
    from app.config import settings
    from app.identity import Role

    monkeypatch.setattr(settings, "identity_anonymous_role", Role.READ_ONLY.value)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        result = await client.get("/api/import-money/status")
        assert result.status_code == 200
        assert result.json()["imported"] is False
        refused = await client.post(
            "/api/import-money/commit", json={"parse_id": "missing"}
        )
        assert refused.status_code == 403
