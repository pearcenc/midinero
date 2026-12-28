"""Settings curation and exact-content review of chat playbook proposals."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import chat_mcp, chat_policies, playbook_learning, playbook_store
from app import repositories as repo
from app.authz import read_safe
from app.config import settings
from app.db import get_session
from app.models import (
    Account,
    ChatMessage,
    ChatRole,
    Playbook,
    PlaybookDraft,
    PlaybookRevision,
)
from app.playbook_content import PlaybookContent, normalized
from app.playbook_recall import reference_status

router = APIRouter(prefix="/api", tags=["playbooks"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]


class RevisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_revision: int = Field(ge=1)
    body: PlaybookContent
    republish: bool = False


class DraftCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    playbook_id: UUID | None = None
    source_turn_id: int | None = Field(default=None, gt=0)


class DraftReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    body: PlaybookContent
    confirmed_outcome: bool = False


class DraftDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=32, max_length=32)
    version: int = Field(ge=1)


def revision_out(revision: PlaybookRevision) -> dict[str, object]:
    return {
        "id": str(revision.playbook_id),
        "revision": revision.revision,
        "body": PlaybookContent.model_validate(revision.body).model_dump(mode="json"),
        "source_session_id": revision.source_session_id,
        "created_at": revision.created_at.replace(tzinfo=UTC).isoformat(),
    }


async def item_out(
    db: AsyncSession, parent: Playbook, row: PlaybookRevision
) -> dict[str, object]:
    return {
        **revision_out(row),
        "archived": parent.archived,
        "last_verified_revision": parent.last_verified_revision,
        "last_verified_at": parent.last_verified_at.replace(tzinfo=UTC).isoformat()
        if parent.last_verified_at
        else None,
        "last_verified_turn_id": parent.last_verified_turn_id,
        "reference_problems": await reference_status(
            db, PlaybookContent.model_validate(row.body)
        ),
    }


def draft_out(draft: PlaybookDraft) -> dict[str, object]:
    return {
        "id": str(draft.id),
        "session_id": draft.session_id,
        "source_turn_id": draft.source_turn_id,
        "playbook_id": str(draft.playbook_id) if draft.playbook_id else None,
        "base_revision": draft.base_revision,
        "version": draft.version,
        "body": PlaybookContent.model_validate(draft.body).model_dump(mode="json"),
        "evidence": draft.evidence,
        "state": draft.state,
        "expires_at": draft.expires_at.replace(tzinfo=UTC).isoformat(),
        "review_token": draft.review_token if draft.state == "review" else None,
        "saved_playbook_id": str(draft.saved_playbook_id)
        if draft.saved_playbook_id
        else None,
        "saved_revision": draft.saved_revision,
    }


def conflict(exc: playbook_store.RevisionConflict) -> HTTPException:
    return HTTPException(
        409,
        {
            "message": "Review the current revision before saving",
            "current_revision": exc.current,
        },
    )


async def write_transaction(db: AsyncSession) -> None:
    await (await db.connection()).exec_driver_sql("BEGIN IMMEDIATE")


@router.get("/settings/playbooks")
@read_safe
async def list_playbooks(
    session: SessionDep, query: str = ""
) -> list[dict[str, object]]:
    query = normalized(query[:150])
    return [
        await item_out(session, parent, row)
        for parent, row in await playbook_store.library(session)
        if not query
        or query
        in normalized(
            " ".join(
                [
                    str(row.body["title"]),
                    str(row.body["scope"]),
                    str(row.body["aliases"]),
                ]
            )
        )
    ]


@router.get("/settings/playbooks/references")
async def available_references(session: SessionDep) -> list[dict[str, object]]:
    accounts = await session.scalars(select(Account).order_by(Account.name, Account.id))
    references: list[dict[str, object]] = [
        {
            "label": account.name,
            "reference": {
                "kind": "account",
                "account_id": account.id,
                "generation": playbook_store.account_generation(account),
            },
        }
        for account in accounts
    ]
    references.extend(
        {
            "label": f"{service.name} · {tool}",
            "reference": {
                "kind": "mcp_tool",
                "service_id": service.id,
                "tool": tool,
                "revision": service.approval_revision(),
            },
        }
        for service in chat_mcp.registrations()
        if service.enabled
        for tool in service.tools
    )
    return references


@router.get("/settings/playbooks/{playbook_id}/revisions")
@read_safe
async def revisions(playbook_id: UUID, session: SessionDep) -> list[dict[str, object]]:
    rows = await session.scalars(
        select(PlaybookRevision)
        .where(PlaybookRevision.playbook_id == playbook_id)
        .order_by(PlaybookRevision.revision.desc())
        .limit(100)
    )
    return [revision_out(row) for row in rows]


@router.post("/settings/playbooks", status_code=201)
async def create_playbook(
    body: PlaybookContent, session: SessionDep
) -> dict[str, object]:
    await write_transaction(session)
    try:
        row = await playbook_store.publish(session, body)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await session.commit()
    return revision_out(row)


@router.put("/settings/playbooks/{playbook_id}")
async def update_playbook(
    playbook_id: UUID, edit: RevisionInput, session: SessionDep
) -> dict[str, object]:
    await write_transaction(session)
    try:
        row = await playbook_store.publish(
            session,
            edit.body,
            playbook_id=playbook_id,
            base=edit.base_revision,
            republish=edit.republish,
        )
    except playbook_store.RevisionConflict as exc:
        raise conflict(exc) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await session.commit()
    return revision_out(row)


@router.delete("/settings/playbooks/{playbook_id}", status_code=204)
async def archive_playbook(
    playbook_id: UUID, base_revision: int, session: SessionDep
) -> None:
    await write_transaction(session)
    try:
        await playbook_store.archive(session, playbook_id, base_revision)
    except playbook_store.RevisionConflict as exc:
        raise conflict(exc) from exc
    await session.commit()


async def chat_with_data(db: AsyncSession, chat_id: int) -> None:
    chat = await repo.get_chat_session(db, chat_id)
    if chat is None or not chat.tools_enabled:
        raise HTTPException(409, "An active chat with Data access is required")


async def load_draft(db: AsyncSession, chat_id: int, draft_id: UUID) -> PlaybookDraft:
    await chat_with_data(db, chat_id)
    draft = await db.get(PlaybookDraft, draft_id)
    if draft is None or draft.session_id != chat_id:
        raise HTTPException(404, "Playbook draft not found")
    return draft


def check_open(draft: PlaybookDraft, version: int) -> None:
    if draft.expires_at.replace(tzinfo=UTC) <= datetime.now(UTC):
        raise HTTPException(410, "Review expired. Request a fresh playbook draft.")
    if draft.state not in {"draft", "review"} or draft.version != version:
        raise HTTPException(
            409, "The draft changed or was closed. Reopen it before reviewing."
        )


@router.get("/chat/sessions/{chat_id}/playbook-drafts")
async def list_drafts(chat_id: int, session: SessionDep) -> list[dict[str, object]]:
    await chat_with_data(session, chat_id)
    rows = await session.scalars(
        select(PlaybookDraft)
        .where(
            PlaybookDraft.session_id == chat_id,
            PlaybookDraft.state.in_(("draft", "review")),
            PlaybookDraft.expires_at > datetime.now(UTC),
        )
        .order_by(PlaybookDraft.expires_at.desc())
        .limit(10)
    )
    return [draft_out(row) for row in rows]


@router.post("/chat/sessions/{chat_id}/playbook-drafts", status_code=201)
async def create_draft(
    chat_id: int, body: DraftCreate, session: SessionDep
) -> dict[str, object]:
    await write_transaction(session)
    await chat_with_data(session, chat_id)
    draft = await playbook_learning.create_draft(
        session, chat_id, target=body.playbook_id, source_turn_id=body.source_turn_id
    )
    if draft is None:
        raise HTTPException(409, "No source task is available to draft a playbook")
    await session.commit()
    return draft_out(draft)


@router.put("/chat/sessions/{chat_id}/playbook-drafts/{draft_id}/review")
async def review_draft(
    chat_id: int, draft_id: UUID, review: DraftReview, session: SessionDep
) -> dict[str, object]:
    await write_transaction(session)
    draft = await load_draft(session, chat_id, draft_id)
    check_open(draft, review.version)
    if (
        draft.evidence.get("ready") is not True
        or not review.confirmed_outcome
        or not await playbook_learning.can_confirm(
            session, chat_id, draft.source_turn_id
        )
    ):
        raise HTTPException(
            409, "Verify the source task and its successful outcome before reviewing"
        )
    try:
        body = await playbook_store.bind_accounts(session, review.body)
    except ValueError as exc:
        raise HTTPException(409, "Review the account references before saving") from exc
    owner = chat_policies.binding(settings, enroll=True)
    if owner is None:
        raise HTTPException(409, "Review requires the current database file")
    draft.version += 1
    draft.body = body.model_dump(mode="json")
    draft.review_binding = owner
    draft.state = "review"
    draft.review_token = uuid4().hex
    await session.commit()
    return draft_out(draft)


@router.post("/chat/sessions/{chat_id}/playbook-drafts/{draft_id}/accept")
async def accept_draft(
    chat_id: int, draft_id: UUID, decision: DraftDecision, session: SessionDep
) -> dict[str, object]:
    await write_transaction(session)
    draft = await load_draft(session, chat_id, draft_id)
    if not draft.review_binding or draft.review_binding != chat_policies.binding(
        settings
    ):
        raise HTTPException(409, "Review this draft in the current database")
    if (
        draft.state == "saved"
        and draft.version == decision.version
        and draft.review_token == decision.token
        and draft.saved_playbook_id is not None
    ):
        row = await session.get(
            PlaybookRevision, (draft.saved_playbook_id, draft.saved_revision)
        )
        if row is not None:
            return revision_out(row)
    check_open(draft, decision.version)
    if (
        draft.state != "review"
        or draft.review_token != decision.token
        or not await playbook_learning.can_confirm(
            session, chat_id, draft.source_turn_id
        )
    ):
        raise HTTPException(
            409, "Review the exact version and confirm the source outcome first"
        )
    if draft.playbook_id is not None:
        parent = await session.get(Playbook, draft.playbook_id)
        if parent is None or parent.archived:
            raise HTTPException(409, "The target playbook is no longer active")
    try:
        row = await playbook_store.publish(
            session,
            PlaybookContent.model_validate(draft.body),
            playbook_id=draft.playbook_id,
            base=draft.base_revision,
            origin=chat_id,
        )
    except playbook_store.RevisionConflict as exc:
        raise conflict(exc) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    draft.state = "saved"
    draft.saved_playbook_id = row.playbook_id
    draft.saved_revision = row.revision
    await session.commit()
    return revision_out(row)


@router.delete("/chat/sessions/{chat_id}/playbook-drafts/{draft_id}", status_code=204)
async def cancel_draft(chat_id: int, draft_id: UUID, session: SessionDep) -> None:
    await write_transaction(session)
    draft = await load_draft(session, chat_id, draft_id)
    if draft.state == "saved":
        raise HTTPException(409, "This draft was already published")
    draft.state = "cancelled"
    draft.review_token = None
    await session.commit()


@router.post(
    "/chat/sessions/{chat_id}/turns/{turn_id}/verify-playbook", status_code=204
)
async def verify_use(chat_id: int, turn_id: int, session: SessionDep) -> None:
    await write_transaction(session)
    if not await playbook_learning.can_confirm(session, chat_id, turn_id):
        raise HTTPException(409, "This task has unresolved checks or did not complete")
    source = await session.scalar(
        select(ChatMessage).where(
            ChatMessage.session_id == chat_id,
            ChatMessage.turn_id == turn_id,
            ChatMessage.role == ChatRole.ASSISTANT,
        )
    )
    recalled = (
        playbook_learning.recalled_from_activity(source) if source is not None else None
    )
    if recalled is None:
        raise HTTPException(409, "This task did not use a playbook")
    playbook_id, revision = recalled
    current = await playbook_store.current(session, playbook_id)
    if current is None or current[0].archived or current[0].revision != revision:
        raise HTTPException(409, "The playbook used for this task has changed")
    await playbook_store.mark_verified(session, playbook_id, revision, turn_id)
    await session.commit()
