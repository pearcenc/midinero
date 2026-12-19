"""Browser test helpers mounted only in test mode."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session

router = APIRouter(prefix="/test-support", tags=["test-support"])

# Every app table a browser e2e touches, for /clear-db (foreign-key safe order).
_CLEAR_TABLES = (
    "money_import_record",
    "mcp_access",
    "grid_layouts",
    "chat_uploads",
    "chat_report_revisions",
    "chat_reports",
    "application_settings",
    "ledger_occurrence_links",
    "recurring_occurrences",
    "recurring_occurrence_overrides",
    "recurring_items",
    "payees",
    "labels",
    "ledger_import_overrides",
    "ledger_entries",
    "imports",
    "import_batches",
    "account_identifiers",
    "accounts",
)

_SessionDep = Annotated[AsyncSession, Depends(get_session)]


@router.post("/clear-db", status_code=204)
async def clear_db(session: _SessionDep) -> None:
    """Wipe every app table so browser e2e tests operate on a clean database.

    Test-support only (mounted behind ``MIDINERO_TEST_MODE=1``): lets the e2e
    clear state aggressively between tests. Returns 204. Deletes in
    foreign-key-safe order; the schema and migrations are untouched.
    """
    from app.reports import clear_unreviewed

    clear_unreviewed()
    for table in _CLEAR_TABLES:
        await session.execute(text(f"DELETE FROM {table}"))
    await session.commit()
    # Every chat's local sandbox folder goes with the chats (#0399).
    from app import sandbox, settings_file
    from app.config import settings

    sandbox.delete_all_session_folders(settings)
    # App-wide settings are in the settings file now (#0425). Only a disposable
    # one is reset, by the same name rule every test path follows.
    if settings_file.path().name.endswith(".test.json"):
        settings_file.update(settings_file.defaults())


class UnreviewedReportBody(BaseModel):
    content: str
    session_id: int | None = Field(default=None, ge=1)
    expected_revision: int = Field(default=0, ge=0)


@router.post("/unreviewed-report")
async def unreviewed_report(
    body: UnreviewedReportBody, session: _SessionDep
) -> dict[str, int]:
    """Exercise CSP/sandbox with review deliberately bypassed, in test mode only."""
    from app import reports
    from app import repositories as repo
    from app.report_review import MAX_REPORT_BYTES

    content = body.content
    if len(content.encode("utf-8")) > MAX_REPORT_BYTES:
        raise HTTPException(status_code=422, detail="Report too large")
    chat_id = body.session_id
    if chat_id is None:
        chat = await repo.create_chat_session(
            session,
            title="Synthetic boundary",
            search_enabled=False,
            tools_enabled=True,
        )
        chat_id = chat.id
    stored = await repo.append_report_revision(
        session,
        session_id=chat_id,
        expected_revision=body.expected_revision,
        content=content,
        title="Synthetic boundary",
        findings=[],
        turn_id=None,
        keep=50,
    )
    if stored is None:
        raise HTTPException(status_code=409, detail="Report revision conflict")
    await session.commit()
    reports.mark_unreviewed(chat_id, stored.revision)
    return {"session_id": chat_id, "revision": stored.revision}


class ChatSessionBody(BaseModel):
    title: str = "Synthetic chat"
    tools_enabled: bool = True


@router.post("/chat-session")
async def chat_session(body: ChatSessionBody, session: _SessionDep) -> dict[str, int]:
    """A chat session without a configured model, for browser e2e (#0414)."""
    from app import repositories as repo

    chat = await repo.create_chat_session(
        session,
        title=body.title,
        search_enabled=False,
        tools_enabled=body.tools_enabled,
    )
    await session.commit()
    return {"session_id": chat.id}


class ChatUserMessageBody(BaseModel):
    session_id: int
    content: str = ""
    upload_ids: list[int] = Field(default_factory=list)


@router.post("/chat-user-message")
async def chat_user_message(
    body: ChatUserMessageBody, session: _SessionDep
) -> dict[str, int]:
    """Record a user message with its uploads as the send endpoint does (#0414).

    Browser e2e has no model, so it stubs the reply stream and records the
    user's turn here; a reload then reads the chips back from the real API.
    """
    from app import repositories as repo
    from app.models import ChatRole

    message = await repo.add_chat_message(
        session, session_id=body.session_id, role=ChatRole.USER, content=body.content
    )
    for upload_id in body.upload_ids:
        upload = await repo.get_chat_upload(session, body.session_id, upload_id)
        if upload is None or upload.message_id is not None:
            raise HTTPException(status_code=422, detail="not an unsent upload")
        upload.message_id = message.id
    await session.commit()
    return {"message_id": message.id}


class SandboxRunBody(BaseModel):
    code: str
    timeout_seconds: int = Field(default=30, ge=1, le=120)
    session: str = "test-support"


@router.post("/sandbox-run")
async def sandbox_run(body: SandboxRunBody) -> dict[str, object]:
    """Run code on the local sandbox host exactly as ``run_python`` would (#0403).

    Test mode only: the desktop suite drives the real channel — backend, shell,
    hidden renderer, worker — with this, and probes the boundary from inside.
    """
    from app import sandbox_hosts
    from app.config import settings

    host = sandbox_hosts.current_host(settings)
    if host is None:
        raise HTTPException(status_code=404, detail="no local sandbox host")
    job: dict[str, object] = {
        "files": {},
        "code": body.code,
        "script": None,
        "args": [],
        "timeout_ms": body.timeout_seconds * 1000,
        "output_cap": 200_000,
    }
    try:
        result = await host.run(body.session, job)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"host": host.kind, **result}
