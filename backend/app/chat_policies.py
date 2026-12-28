"""Resolve current tool policy and journal user changes (#0486)."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from typing import Literal
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from app import repositories as repo
from app import settings_file
from app.chat_grant import McpApprovalScope
from app.config import Settings
from app.models import ChatToolPolicy, ChatToolPolicyEvent, ChatTurn, ChatTurnStatus

PolicyMode = Literal["prompt", "session", "always"]
PolicyChange = Literal["prompt", "session", "always", "inherit"]
Rules = dict[tuple[str, str, str, int], ChatToolPolicy]


BUILTIN_SERVICE = "builtin"
BUILTIN_REVISION = "1"


def builtin_scope(chat_id: int, tool: str) -> McpApprovalScope:
    return McpApprovalScope(chat_id, BUILTIN_SERVICE, BUILTIN_REVISION, tool)


async def builtin_rule(
    session: AsyncSession, config: Settings, chat_id: int, tool: str
) -> ChatToolPolicy | None:
    owner = binding(config)
    return direct(
        await load_rules(session, owner, chat_id), builtin_scope(chat_id, tool)
    )


def binding(config: Settings, *, enroll: bool = False) -> str | None:
    """Bind to the installation and actual file, including same-path replacement."""
    database = make_url(config.database_url).database
    if not database or database == ":memory:":
        return None
    path = Path(database).resolve()
    try:
        stat = path.stat()
    except OSError:
        return None
    installation = settings_file.values()["chat_policy_installation"]
    if installation is None:
        if not enroll:
            return None
        installation = uuid4().hex
        settings_file.update({"chat_policy_installation": installation})
    identity = [
        installation,
        str(path),
        stat.st_dev,
        stat.st_ino,
        getattr(stat, "st_birthtime_ns", getattr(stat, "st_birthtime", None)),
    ]
    return sha256(json.dumps(identity).encode()).hexdigest()


async def load_rules(session: AsyncSession, owner: str | None, chat_id: int) -> Rules:
    if owner is None:
        return {}
    rows = await session.scalars(
        select(ChatToolPolicy).where(
            ChatToolPolicy.binding == owner,
            ChatToolPolicy.chat_scope.in_((0, chat_id)),
        )
    )
    return {
        (row.service_id, row.revision, row.tool, row.chat_scope): row for row in rows
    }


def direct(rules: Rules, scope: McpApprovalScope) -> ChatToolPolicy | None:
    key = (scope.service_id, scope.revision, scope.tool or "")
    return rules.get((*key, scope.session_id)) or rules.get((*key, 0))


def effective(rules: Rules, scope: McpApprovalScope) -> ChatToolPolicy | None:
    from dataclasses import replace

    return direct(rules, scope) or direct(rules, replace(scope, tool=None))


def summary(rule: ChatToolPolicy) -> dict[str, object]:
    return {
        "id": rule.id.hex,
        "service_id": rule.service_id,
        "revision": rule.revision,
        "tool": rule.tool or None,
        "scope": "session" if rule.chat_scope else "durable",
        "mode": rule.mode,
    }


async def change(
    session: AsyncSession,
    *,
    owner: str,
    scope: McpApprovalScope,
    mode: PolicyChange,
) -> None:
    rules = await load_rules(session, owner, scope.session_id)
    key = (scope.service_id, scope.revision, scope.tool or "")
    removed = []
    for chat_scope in (0, scope.session_id):
        if (previous := rules.get((*key, chat_scope))) is not None:
            if mode == "session" and chat_scope == 0 and previous.mode == "prompt":
                continue
            removed.append(summary(previous))
            await session.delete(previous)
    await session.flush()
    created = None
    if mode != "inherit":
        created = ChatToolPolicy(
            binding=owner,
            service_id=scope.service_id,
            revision=scope.revision,
            tool=scope.tool or "",
            chat_scope=scope.session_id if mode == "session" else 0,
            mode=mode,
        )
        session.add(created)
        await session.flush()
    session.add(
        ChatToolPolicyEvent(
            session_id=scope.session_id,
            change={
                "action": mode,
                "service_id": scope.service_id,
                "tool": scope.tool,
                "removed": removed,
                "saved": summary(created) if created else None,
            },
        )
    )


async def clear_chat_rules(session: AsyncSession, chat_id: int, reason: str) -> None:
    rows = (
        await session.scalars(
            select(ChatToolPolicy).where(ChatToolPolicy.chat_scope == chat_id)
        )
    ).all()
    if rows:
        await session.execute(
            delete(ChatToolPolicy).where(ChatToolPolicy.chat_scope == chat_id)
        )
        session.add(
            ChatToolPolicyEvent(
                session_id=chat_id,
                change={"action": reason, "removed": [summary(row) for row in rows]},
            )
        )


async def history(session: AsyncSession, chat_id: int) -> list[dict[str, object]]:
    rows = await session.scalars(
        select(ChatToolPolicyEvent)
        .where(ChatToolPolicyEvent.session_id == chat_id)
        .order_by(ChatToolPolicyEvent.id.desc())
        .limit(30)
    )
    return [
        {"id": row.id, "at": row.created_at.isoformat(), **row.change} for row in rows
    ]


async def active(session: AsyncSession, chat_id: int, turn_id: int | None) -> bool:
    chat = await repo.get_chat_session(session, chat_id)
    if chat is None or not chat.tools_enabled or turn_id is None:
        return False
    turn = await session.get(ChatTurn, turn_id)
    return (
        turn is not None
        and turn.session_id == chat_id
        and turn.status == ChatTurnStatus.ACTIVE
    )
