"""Import-from-Microsoft-Money API (Phase 4).

Endpoints under ``/api/import-money``:

* ``GET /status`` — the per-file import record and saved summary (#0460).
* ``POST /parse`` — upload a ``.mny`` plus the decryption password (Model B);
  runs the self-contained ``app.mnymoney`` parser to produce the live scheduled
  series grouped by Money account, caching the normalized parse server-side
  under a ``parse_id``. An imported database is refused before body parsing.
* ``POST /commit`` — resolve accounts, create schedules and posted history,
  and derive native category labels or apply explicit source mappings (#0392).

Security: the password reaches the JVM only through the ``MNYPW`` env var set
around the export call (:func:`app.services.preview_money_import` /
:func:`app.importmoney.parse_money`). It is never logged, persisted, or echoed
in any response, and it is not sent again on commit (the parse id refers only
to the cached normalized series).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile

import app.services as services
from app.authz import read_safe
from app.db import get_session
from app.schemas import (
    ImportMoneyCommitRequest,
    ImportMoneyCommitResponse,
    ImportMoneyParseResponse,
    ImportMoneyStatus,
)

router = APIRouter(prefix="/api/import-money", tags=["import-money"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def already_imported(exc: services.MoneyAlreadyImported) -> HTTPException:
    return HTTPException(
        status_code=409, detail={"code": exc.code, "message": str(exc)}
    )


@router.get("/status", response_model=ImportMoneyStatus)
@read_safe
async def money_import_status(session: SessionDep) -> ImportMoneyStatus:
    return await services.money_import_status(session)


@router.post(
    "/parse",
    response_model=ImportMoneyParseResponse,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file", "password"],
                        "properties": {
                            "file": {"type": "string", "format": "binary"},
                            "password": {"type": "string", "format": "password"},
                        },
                    }
                }
            },
        }
    },
)
async def parse_money_upload(
    request: Request, session: SessionDep
) -> ImportMoneyParseResponse:
    """Refuse an imported database before parsing multipart data or reading credentials."""
    try:
        await services.require_money_import_available(session)
        async with request.form() as form:
            file = form.get("file")
            password = form.get("password")
            if not isinstance(file, UploadFile) or not isinstance(password, str):
                raise HTTPException(
                    status_code=422, detail="A Money file and password are required."
                )
            filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[
                -1
            ] or None
            return await services.preview_money_import(
                session, await file.read(), password, filename=filename
            )
    except services.MoneyAlreadyImported as exc:
        raise already_imported(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/commit", response_model=ImportMoneyCommitResponse)
async def commit_money_import(
    body: ImportMoneyCommitRequest, session: SessionDep
) -> ImportMoneyCommitResponse:
    """Commit a parsed ``.mny``: create missing accounts + mapped series."""
    try:
        return await services.commit_money_import(
            session, body.parse_id, label_mapping=body.label_mapping
        )
    except services.MoneyAlreadyImported as exc:
        raise already_imported(exc) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
