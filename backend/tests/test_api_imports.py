"""DB-free unit tests for the imports API router (direct handler calls)."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.api import imports as imports_api
from app.schemas import ImportParseResponse, ImportSummary


class _File:
    async def read(self) -> bytes:
        return b"ofx-data"


class _Session:
    async def commit(self) -> None:
        pass


async def test_parse_upload(monkeypatch) -> None:
    preview = ImportParseResponse(
        kind="bank",
        identifiers={"kind": "bank", "routing_number": "R", "account_number": "A"},
        institution_id="F",
        transactions=[],
        transaction_count=0,
        total_amount="0",
        bound_account_id=None,
    )

    async def fake_preview(_session, _data) -> ImportParseResponse:
        return preview

    monkeypatch.setattr(imports_api.services, "preview_import", fake_preview)
    out = await imports_api.parse_upload(_Session(), file=_File())
    assert out.transaction_count == 0


async def test_commit_upload_success(monkeypatch) -> None:
    summary = ImportSummary(account_id=1, inserted_count=2, skipped_count=0)

    async def fake_commit(_session, _data, _account_id) -> ImportSummary:
        return summary

    monkeypatch.setattr(imports_api.services, "commit_import", fake_commit)
    out = await imports_api.commit_upload(1, _Session(), file=_File())
    assert out.inserted_count == 2


async def test_commit_upload_unknown_account(monkeypatch) -> None:
    async def fake_commit(_session, _data, _account_id):
        raise LookupError("account 999 does not exist")

    monkeypatch.setattr(imports_api.services, "commit_import", fake_commit)
    with pytest.raises(HTTPException) as exc:
        await imports_api.commit_upload(999, _Session(), file=_File())
    assert exc.value.status_code == 404
    assert "account 999" in exc.value.detail
