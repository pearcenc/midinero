"""Repositories and local search for approved playbook revisions."""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.memory import memory_match_expression
from app.models import Account, Playbook, PlaybookRevision
from app.playbook_content import AccountReference, PlaybookContent, Reference

ACTIVE = select(Playbook, PlaybookRevision).join(
    PlaybookRevision,
    (PlaybookRevision.playbook_id == Playbook.id)
    & (PlaybookRevision.revision == Playbook.revision),
)
MAX_ACTIVE = 100


class RevisionConflict(Exception):
    def __init__(self, current: int) -> None:
        self.current = current


async def current(
    db: AsyncSession, playbook_id: UUID
) -> tuple[Playbook, PlaybookRevision] | None:
    row = (await db.execute(ACTIVE.where(Playbook.id == playbook_id))).one_or_none()
    return (row[0], row[1]) if row is not None else None


async def library(db: AsyncSession) -> list[tuple[Playbook, PlaybookRevision]]:
    rows = await db.execute(
        ACTIVE.order_by(Playbook.archived, PlaybookRevision.created_at.desc()).limit(
            200
        )
    )
    return [(parent, revision) for parent, revision in rows.tuples()]


async def active_library(db: AsyncSession) -> list[tuple[Playbook, PlaybookRevision]]:
    rows = await db.execute(
        ACTIVE.where(Playbook.archived.is_(False)).limit(MAX_ACTIVE)
    )
    return [(parent, revision) for parent, revision in rows.tuples()]


async def ranked(db: AsyncSession, query: str) -> list[UUID]:
    expression = memory_match_expression(query)
    if expression is None:
        return []
    rows = await db.execute(
        text("""
        SELECT playbook_id FROM playbooks_fts WHERE playbooks_fts MATCH :query
        ORDER BY bm25(playbooks_fts, 0, 6, 6, 3, 1), playbook_id LIMIT 100
    """),
        {"query": expression},
    )
    return [UUID(row[0]) for row in rows]


async def _remove_index(db: AsyncSession, playbook_id: UUID) -> None:
    await db.execute(
        text("DELETE FROM playbooks_fts WHERE playbook_id = :id"),
        {"id": playbook_id.hex},
    )


def account_generation(account: Account) -> str:
    identity = f"{account.id}:{account.created_at.replace(tzinfo=UTC).isoformat()}"
    return sha256(identity.encode()).hexdigest()


async def bind_accounts(db: AsyncSession, body: PlaybookContent) -> PlaybookContent:
    refs: list[Reference] = []
    for reference in body.references:
        if isinstance(reference, AccountReference) and reference.generation is None:
            account = await db.get(Account, reference.account_id)
            if account is None:
                raise ValueError("A selected account is unavailable")
            reference = reference.model_copy(
                update={"generation": account_generation(account)}
            )
        refs.append(reference)
    return PlaybookContent.model_validate({**body.model_dump(), "references": refs})


async def publish(
    db: AsyncSession,
    body: PlaybookContent,
    *,
    playbook_id: UUID | None = None,
    base: int = 0,
    origin: int | None = None,
    republish: bool = False,
) -> PlaybookRevision:
    body = await bind_accounts(db, body)
    if (playbook_id is None or republish) and len(
        await active_library(db)
    ) >= MAX_ACTIVE:
        raise ValueError("Archive a playbook before adding another")
    if playbook_id is None:
        parent = Playbook(revision=1, archived=False)
        db.add(parent)
        await db.flush()
        playbook_id = parent.id
    else:
        result = await db.execute(
            update(Playbook)
            .where(
                Playbook.id == playbook_id,
                Playbook.revision == base,
                Playbook.archived.is_(republish),
            )
            .values(revision=base + 1, archived=False)
            .returning(Playbook.id)
        )
        if result.scalar_one_or_none() is None:
            latest = await db.get(Playbook, playbook_id)
            raise RevisionConflict(latest.revision if latest else 0)
    row = PlaybookRevision(
        playbook_id=playbook_id,
        revision=base + 1,
        body=body.model_dump(mode="json"),
        source_session_id=origin,
    )
    db.add(row)
    await _remove_index(db, playbook_id)
    await db.execute(
        text("""
        INSERT INTO playbooks_fts (playbook_id, title, aliases, scope, procedure)
        VALUES (:id, :title, :aliases, :scope, :procedure)
    """),
        {
            "id": playbook_id.hex,
            "title": body.title,
            "aliases": " ".join(body.aliases),
            "scope": body.scope,
            "procedure": " ".join(body.procedure),
        },
    )
    await db.flush()
    return row


async def archive(db: AsyncSession, playbook_id: UUID, base: int) -> None:
    result = await db.execute(
        update(Playbook)
        .where(
            Playbook.id == playbook_id,
            Playbook.revision == base,
            Playbook.archived.is_(False),
        )
        .values(archived=True)
        .returning(Playbook.id)
    )
    if result.scalar_one_or_none() is None:
        parent = await db.get(Playbook, playbook_id)
        raise RevisionConflict(parent.revision if parent else 0)
    await _remove_index(db, playbook_id)


async def mark_verified(
    db: AsyncSession, playbook_id: UUID, revision: int, turn_id: int
) -> None:
    await db.execute(
        update(Playbook)
        .where(
            Playbook.id == playbook_id,
            Playbook.revision == revision,
            Playbook.archived.is_(False),
        )
        .values(
            last_verified_revision=revision,
            last_verified_at=datetime.now(UTC),
            last_verified_turn_id=turn_id,
        )
    )
