"""DB-free unit tests for the import-money API router (Phase 4).

These call the router handlers directly with the service layer monkeypatched
(no database), matching the pattern in ``test_api_imports.py``. They pin the
REST contract — the endpoints' status codes, error mapping, and the guarantee
that the password never appears in any response.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from io import BytesIO

import pytest
from fastapi import HTTPException
from starlette.datastructures import UploadFile

from app.api import import_money as api
from app.schemas import (
    ImportMoneyCommitRequest,
    ImportMoneyCommitResponse,
    ImportMoneyParseResponse,
)


class _Request:
    def __init__(self, password):
        self.password = password

    @asynccontextmanager
    async def form(self):
        yield {
            "file": UploadFile(BytesIO(b"mny-bytes"), filename="books.mny"),
            "password": self.password,
        }


@pytest.fixture(autouse=True)
def available(monkeypatch):
    async def check(_session):
        pass

    monkeypatch.setattr(api.services, "require_money_import_available", check)


class _Session:
    async def commit(self) -> None:
        pass


def _preview(parse_id: str = "abc123") -> ImportMoneyParseResponse:
    return ImportMoneyParseResponse(
        parse_id=parse_id,
        accounts=[],
        series=[],
        bill_count=0,
        deposit_count=0,
        register_count=0,
    )


async def test_parse_upload_mocks_service(monkeypatch) -> None:
    async def fake_preview(
        session, data: bytes, password: str, *, filename=None
    ) -> ImportMoneyParseResponse:
        assert data == b"mny-bytes"
        assert password == "sekret"
        return _preview()

    monkeypatch.setattr(api.services, "preview_money_import", fake_preview)
    out = await api.parse_money_upload(_Request("sekret"), _Session())
    assert out.parse_id == "abc123"


async def test_parse_password_never_in_response(monkeypatch) -> None:
    # The password is supplied (Model B) but must never leak into the
    # serialized response — it goes only into the JVM env.
    async def fake_preview(_session, _data, _pw, *, filename=None):
        return _preview()

    monkeypatch.setattr(api.services, "preview_money_import", fake_preview)
    out = await api.parse_money_upload(_Request("super-secret-pw"), _Session())
    assert "super-secret-pw" not in out.model_dump_json()


async def test_parse_upload_value_error_is_400(monkeypatch) -> None:
    async def boom(_session, _data, _pw, *, filename=None):
        raise ValueError("could not parse the .mny file")

    monkeypatch.setattr(api.services, "preview_money_import", boom)
    with pytest.raises(HTTPException) as exc:
        await api.parse_money_upload(_Request("sekret"), _Session())
    assert exc.value.status_code == 400
    assert "could not parse" in exc.value.detail


async def test_commit_upload_success(monkeypatch) -> None:
    summary = ImportMoneyCommitResponse(created_count=2)

    async def fake_commit(
        _session, _parse_id, *, label_mapping=None
    ) -> ImportMoneyCommitResponse:
        return summary

    monkeypatch.setattr(api.services, "commit_money_import", fake_commit)
    body = ImportMoneyCommitRequest(parse_id="p")
    out = await api.commit_money_import(body, _Session())
    assert out.created_count == 2


async def test_commit_forwards_explicit_source_label_mapping(monkeypatch) -> None:
    mapping = {"category:EXPENSE:Synthetic": "Existing label"}

    async def fake_commit(_session, _parse_id, *, label_mapping=None):
        assert label_mapping == mapping
        return ImportMoneyCommitResponse(created_count=0)

    monkeypatch.setattr(api.services, "commit_money_import", fake_commit)
    await api.commit_money_import(
        ImportMoneyCommitRequest(parse_id="p", label_mapping=mapping), _Session()
    )


async def test_commit_missing_parse_is_404(monkeypatch) -> None:
    async def fake(_session, _parse_id, *, label_mapping=None):
        raise LookupError("parse result not found — re-parse the .mny file first")

    monkeypatch.setattr(api.services, "commit_money_import", fake)
    body = ImportMoneyCommitRequest(parse_id="p")
    with pytest.raises(HTTPException) as exc:
        await api.commit_money_import(body, _Session())
    assert exc.value.status_code == 404
    assert "re-parse" in exc.value.detail


async def test_commit_credit_target_is_400(monkeypatch) -> None:
    # A schedule cannot attach to a credit account; the service raises and the
    # router maps it to a 400 without any account-mapping detail leaking.
    async def fake(_session, _parse_id, *, label_mapping=None):
        raise ValueError("a recurring series must target a bank account")

    monkeypatch.setattr(api.services, "commit_money_import", fake)
    body = ImportMoneyCommitRequest(parse_id="p")
    with pytest.raises(HTTPException) as exc:
        await api.commit_money_import(body, _Session())
    assert exc.value.status_code == 400
    assert "bank account" in exc.value.detail


def test_parse_openapi_preserves_the_multipart_upload_contract():
    from app.main import app

    body = app.openapi()["paths"]["/api/import-money/parse"]["post"]["requestBody"]
    assert body["required"] is True
    schema = body["content"]["multipart/form-data"]["schema"]
    assert set(schema["required"]) == {"file", "password"}
    assert schema["properties"]["file"]["format"] == "binary"
    assert schema["properties"]["password"]["format"] == "password"
