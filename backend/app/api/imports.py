"""Import API — parse a QFX upload, then commit it to an account.

Either endpoint takes the file as a multipart ``file``, or names a statement the
user dropped into a chat with ``chat_session_id`` + ``upload_id`` (#0417); the
stored bytes then go through exactly the same preview and commit. All writes go
through :mod:`app.services`.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

import app.repositories as repo
import app.services as services
from app import sandbox
from app.config import settings
from app.db import get_session
from app.schemas import ImportParseResponse, ImportSummary

router = APIRouter(prefix="/api/import", tags=["import"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
FileField = Annotated[UploadFile | None, File()]
OptionalInt = Annotated[int | None, Form()]


async def chat_upload_bytes(
    session: AsyncSession, chat_session_id: int, upload_id: int
) -> bytes:
    """The stored bytes of a statement uploaded into a chat (#0417)."""
    chat = await repo.get_chat_session(session, chat_session_id)
    upload = (
        await repo.get_chat_upload(session, chat_session_id, upload_id)
        if chat is not None
        else None
    )
    if chat is None or upload is None:
        raise HTTPException(status_code=404, detail="upload not found in that chat")
    if upload.importable != "ofx":
        raise HTTPException(
            status_code=422, detail=f"{upload.name} is not an OFX/QFX statement"
        )
    store = sandbox.local_sandbox(settings, chat.uid)
    path = store.upload_file(upload.name) if store is not None else None
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="the uploaded file is gone")
    return path.read_bytes()


async def _bytes(
    session: AsyncSession,
    file: UploadFile | None,
    chat_session_id: int | None,
    upload_id: int | None,
) -> bytes:
    if file is not None:
        return await file.read()
    if chat_session_id is not None and upload_id is not None:
        return await chat_upload_bytes(session, chat_session_id, upload_id)
    raise HTTPException(
        status_code=422, detail="send a file, or a chat_session_id and upload_id"
    )


@router.post("/parse", response_model=ImportParseResponse)
async def parse_upload(
    session: SessionDep,
    file: FileField = None,
    chat_session_id: OptionalInt = None,
    upload_id: OptionalInt = None,
) -> ImportParseResponse:
    """Parse a QFX file and report its source, transactions and any repeat."""
    data = await _bytes(session, file, chat_session_id, upload_id)
    return await services.preview_import(session, data)


@router.post("", response_model=ImportSummary)
async def commit_upload(
    account_id: Annotated[int, Form()],
    session: SessionDep,
    file: FileField = None,
    chat_session_id: OptionalInt = None,
    upload_id: OptionalInt = None,
) -> ImportSummary:
    """Commit a QFX file to the given account."""
    data = await _bytes(session, file, chat_session_id, upload_id)
    try:
        return await services.commit_import(session, data, account_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
