"""Chat uploads: files the user attaches to a chat (#0411, #0413).

``POST /api/chat/sessions/{id}/uploads`` takes a multipart upload of one or
more files and writes each one as-is to the chat's backend-owned folder under
``uploads/`` (app/sandbox.py), recording a :class:`app.models.ChatUpload` row.
The backend does not parse or convert the bytes; it only sniffs a media type
and whether the file is an OFX/QFX statement (app/chat_uploads.py).

An upload changes no financial data, so a ReadOnly user may upload (read-safe).
"""

from __future__ import annotations

import hashlib
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

import app.repositories as repo
import app.services as services
from app import sandbox, settings_file
from app.authz import read_safe
from app.chat_uploads import (
    SNIFF_BYTES,
    clean_upload_name,
    detect_importable,
    sniff_media_type,
    upload_path,
)
from app.config import Settings, settings
from app.db import get_session
from app.models import ChatSession, ChatUpload
from app.schemas import ChatUploadOut

router = APIRouter(prefix="/api/chat", tags=["chat"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]

PYVISOR_NOTICE = (
    "The Pyvisor sandbox cannot open uploaded files; data files need the local "
    "sandbox. Images and Import still work."
)


def _in_sandbox(stored_backend: str, settings_: Settings) -> bool:
    return sandbox.effective_backend(stored_backend, settings_) == "pyodide"


def upload_out(
    upload: ChatUpload,
    *,
    in_sandbox: bool = True,
    import_warning: str | None = None,
) -> ChatUploadOut:
    return ChatUploadOut(
        id=upload.id,
        session_id=upload.session_id,
        message_id=upload.message_id,
        name=upload.name,
        path=upload_path(upload.name),
        media_type=upload.media_type,
        size_bytes=upload.size_bytes,
        sha256=upload.sha256,
        importable=upload.importable,
        in_sandbox=in_sandbox,
        sandbox_notice=None if in_sandbox else PYVISOR_NOTICE,
        import_warning=import_warning,
        created_at=upload.created_at,
    )


async def import_warning(
    session: AsyncSession, chat_session: ChatSession, upload: ChatUpload
) -> str | None:
    """The repeat-import warning for a statement upload, if any (#0417)."""
    if upload.importable != "ofx":
        return None
    store = sandbox.local_sandbox(settings, chat_session.uid)
    path = store.upload_file(upload.name) if store is not None else None
    if path is None or not path.is_file():
        return None
    try:
        preview = await services.preview_import(session, path.read_bytes())
    except Exception:  # noqa: BLE001 - an unparseable statement has no warning
        return None
    return preview.repeat_warning


async def uploads_out(
    session: AsyncSession, chat_session: ChatSession, uploads: list[ChatUpload]
) -> list[ChatUploadOut]:
    """Uploads as the chat shows them, with each statement's repeat warning."""
    in_sandbox = uploads_in_sandbox()
    return [
        upload_out(
            upload,
            in_sandbox=in_sandbox,
            import_warning=await import_warning(session, chat_session, upload),
        )
        for upload in uploads
    ]


def uploads_in_sandbox() -> bool:
    """Whether the active sandbox sees ``/workspace/uploads`` (Pyodide only).

    The sandbox choice is app-wide, in the settings file (#0425).
    """
    return _in_sandbox(settings_file.values()["sandbox_backend"], settings)


async def _chat(session: AsyncSession, session_id: int) -> ChatSession:
    chat_session = await repo.get_chat_session(session, session_id)
    if chat_session is None:
        raise HTTPException(status_code=404, detail="chat session not found")
    return chat_session


def _store(chat_session: ChatSession) -> sandbox.LocalSandbox:
    store = sandbox.local_sandbox(settings, chat_session.uid)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="uploads need a database file to keep them beside",
        )
    return store


@router.post(
    "/sessions/{session_id}/uploads",
    response_model=list[ChatUploadOut],
    status_code=status.HTTP_201_CREATED,
)
@read_safe
async def upload_files(
    session_id: int,
    files: Annotated[list[UploadFile], File()],
    session: SessionDep,
) -> list[ChatUploadOut]:
    """Store each file as-is under ``uploads/``; 413 when one does not fit.

    All or nothing: when a file is refused, the ones stored before it in the
    same request are removed again.
    """
    chat_session = await _chat(session, session_id)
    store = _store(chat_session)
    cap = settings.chat_upload_max_bytes
    taken = {u.name for u in await repo.list_chat_uploads(session, session_id)}
    stored: list[ChatUpload] = []
    try:
        for file in files:
            data = await file.read(cap + 1)
            name = clean_upload_name(file.filename or "", taken)
            await store.store_upload(name, data, max_file_bytes=cap)
            taken.add(name)
            head = data[:SNIFF_BYTES]
            stored.append(
                await repo.create_chat_upload(
                    session,
                    session_id=session_id,
                    name=name,
                    media_type=sniff_media_type(head, name),
                    size_bytes=len(data),
                    sha256=hashlib.sha256(data).hexdigest(),
                    importable=detect_importable(head),
                )
            )
    except sandbox.UploadTooLargeError as exc:
        for upload in stored:
            await store.remove_upload(upload.name)
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=str(exc)
        ) from exc
    await session.commit()
    for upload in stored:
        await session.refresh(upload)
    return await uploads_out(session, chat_session, stored)


@router.get("/sessions/{session_id}/uploads", response_model=list[ChatUploadOut])
@read_safe
async def list_uploads(session_id: int, session: SessionDep) -> list[ChatUploadOut]:
    chat_session = await _chat(session, session_id)
    return await uploads_out(
        session, chat_session, await repo.list_chat_uploads(session, session_id)
    )


@router.delete(
    "/sessions/{session_id}/uploads/{upload_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
@read_safe
async def delete_upload(
    session_id: int, upload_id: int, session: SessionDep
) -> Response:
    """Remove an upload that has not been sent with a message yet (#0414)."""
    chat_session = await _chat(session, session_id)
    upload = await repo.get_chat_upload(session, session_id, upload_id)
    if upload is None:
        raise HTTPException(status_code=404, detail="upload not found")
    if upload.message_id is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="an upload sent with a message stays with the chat",
        )
    await session.delete(upload)
    await session.commit()
    await _store(chat_session).remove_upload(upload.name)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
