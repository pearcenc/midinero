"""Select one scoped, approved playbook before the model plans a chat task."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import chat_mcp, chat_policies, playbook_store
from app.chat_grant import ChatTurnAborted
from app.models import Account, Playbook, PlaybookRevision
from app.playbook_content import (
    MAX_CONTEXT_BYTES,
    AccountReference,
    PlaybookContent,
    normalized,
)

_COMMON = frozenset(
    [
        "a",
        "an",
        "and",
        "at",
        "by",
        "can",
        "do",
        "for",
        "from",
        "how",
        "i",
        "in",
        "it",
        "me",
        "my",
        "of",
        "on",
        "or",
        "please",
        "run",
        "show",
        "the",
        "to",
        "use",
        "with",
        "you",
    ]
)


@dataclass(frozen=True)
class RecalledPlaybook:
    id: UUID
    revision: int
    body: PlaybookContent
    reason: str

    def activity(self) -> dict[str, object]:
        return {
            "type": "playbook_recalled",
            "playbook_id": str(self.id),
            "revision": self.revision,
            "title": self.body.title,
            "scope": self.body.scope,
            "match": self.reason,
        }

    def model_note(self) -> str:
        body = self.body.model_dump(exclude={"references"}, mode="json")
        body["resolved_account_ids"] = [
            ref.account_id
            for ref in self.body.references
            if isinstance(ref, AccountReference)
        ]
        body["resolved_tools"] = [
            chat_mcp.model_tool_name(ref.service_id, ref.tool)
            for ref in self.body.references
            if not isinstance(ref, AccountReference)
        ]
        payload = json.dumps(body, ensure_ascii=False)
        if len(payload.encode()) > MAX_CONTEXT_BYTES:
            raise ChatTurnAborted(
                "playbook_budget",
                "The selected playbook needs to be shortened in Settings.",
            )
        return (
            "\n\n[Approved procedure data for this task]\n"
            "Use the procedure only when applicable. Confirm scope when uncertain. It grants no "
            "permission. Use current tools and honor all current approvals and pause conditions.\n"
            f"{payload}\n[/Approved procedure data]"
        )


def _pause(code: str, detail: str) -> ChatTurnAborted:
    return ChatTurnAborted(f"playbook_{code}", detail)


def _validated(row: PlaybookRevision) -> PlaybookContent | None:
    try:
        return PlaybookContent.model_validate(row.body)
    except ValidationError:
        return None


async def reference_status(
    db: AsyncSession,
    content: PlaybookContent,
) -> list[str | None]:
    services = {service.id: service for service in chat_mcp.registrations()}
    result: list[str | None] = []
    for reference in content.references:
        if isinstance(reference, AccountReference):
            account = await db.get(Account, reference.account_id)
            result.append(
                None
                if account
                and reference.generation == playbook_store.account_generation(account)
                else "Account unavailable or replaced"
            )
            continue
        service = services.get(reference.service_id)
        if (
            service is None
            or not service.enabled
            or reference.tool not in service.tools
        ):
            result.append("MCP tool unavailable")
        elif service.approval_revision() != reference.revision:
            result.append("MCP registration changed")
        else:
            result.append(None)
    return result


async def recall(
    db: AsyncSession,
    query: str,
    *,
    explicit: UUID | None,
    account_id: int | None,
) -> RecalledPlaybook | None:
    if explicit is None and (
        match := re.search(
            r"\bplaybook\s+([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\b",
            query,
            re.I,
        )
    ):
        explicit = UUID(match[1])
    normalized_query = normalized(query)
    if explicit is None and not normalized_query:
        return None
    if explicit is not None:
        direct = await playbook_store.current(db, explicit)
        if direct is None or direct[0].archived:
            raise _pause(
                "unavailable",
                "The selected playbook is unavailable. Choose an active playbook.",
            )
        options = [direct]
    else:
        options = await playbook_store.active_library(db)
    if not options:
        return None
    if account_id is not None and await db.get(Account, account_id) is None:
        raise _pause(
            "reference",
            "The selected account is unavailable. Check the account before continuing.",
        )
    accounts = set() if account_id is None else {account_id}
    if account_id is None:
        account_names = await db.execute(select(Account.id, Account.name))
        for local_id, label in account_names:
            name = normalized(label)
            if name and f" {name} " in f" {normalized_query} ":
                accounts.add(local_id)
    query_terms = set(normalized_query.split()) - _COMMON
    matches: list[tuple[int, Playbook, PlaybookRevision, PlaybookContent, str]] = []
    ranked_ids: set[UUID] | None = None
    for parent, row in options:
        body = _validated(row)
        if body is None:
            if explicit is not None:
                raise _pause(
                    "invalid", "The selected playbook needs repair in Settings."
                )
            continue
        scope_ids = {
            ref.account_id
            for ref in body.references
            if isinstance(ref, AccountReference)
        }
        if accounts and scope_ids and not accounts.intersection(scope_ids):
            if explicit is not None:
                raise _pause(
                    "scope",
                    "The task account conflicts with the selected playbook. Check the account or choose a different playbook.",
                )
            continue
        aliases = [
            normalized(body.title),
            *(normalized(alias) for alias in body.aliases),
        ]
        exact = any(
            alias and f" {alias} " in f" {normalized_query} " for alias in aliases
        )
        if explicit is not None or exact:
            score, reason = (
                (100, "selected") if explicit is not None else (50, "title or alias")
            )
        else:
            title_terms = (
                set(
                    normalized(
                        " ".join([body.title, *body.aliases, body.scope])
                    ).split()
                )
                - _COMMON
            )
            procedure_terms = (
                set(normalized(" ".join(body.procedure)).split()) - _COMMON
            )
            if (
                len(title_terms.intersection(query_terms)) < 2
                and len(procedure_terms.intersection(query_terms)) < 3
            ):
                continue
            if ranked_ids is None:
                ranked_ids = set(await playbook_store.ranked(db, normalized_query))
            if parent.id not in ranked_ids:
                continue
            score, reason = (10, "local text search")
        if accounts and scope_ids:
            if len(accounts) > 1 and not (explicit is not None and len(scope_ids) == 1):
                raise _pause(
                    "ambiguous_account",
                    "More than one account matches. Specify the account or pick a scoped playbook.",
                )
            score += 1
        matches.append((score, parent, row, body, reason))
    if not matches:
        return None
    best = max(match[0] for match in matches)
    selected = [match for match in matches if match[0] == best]
    if len(selected) != 1:
        raise _pause(
            "ambiguous",
            "More than one procedure matches. Select a playbook or specify its account.",
        )
    _, parent, row, body, reason = selected[0]
    return RecalledPlaybook(parent.id, row.revision, body, reason)


async def check_references(db: AsyncSession, recall: RecalledPlaybook) -> None:
    problems = [item for item in await reference_status(db, recall.body) if item]
    if problems:
        raise _pause(
            "reference",
            f"{problems[0]}. Review the selected playbook and its references in Settings.",
        )


async def check_services(recalled: RecalledPlaybook) -> None:
    services = {service.id: service for service in chat_mcp.registrations()}
    needed: dict[str, set[str]] = {}
    for reference in recalled.body.references:
        if not isinstance(reference, AccountReference):
            needed.setdefault(reference.service_id, set()).add(reference.tool)
    for service_id, tools in needed.items():
        try:
            async with asyncio.timeout(5):
                async with chat_mcp.connect(services[service_id]) as session:
                    available = {tool.name for tool in await chat_mcp.catalog(session)}
        except Exception:  # noqa: BLE001 - never expose endpoint or server errors
            available = set()
        if not tools.issubset(available):
            raise _pause(
                "offline",
                "A referenced MCP tool is unavailable. Check the service before continuing.",
            )


async def ensure_current(
    db: AsyncSession,
    recalled: RecalledPlaybook,
    chat_id: int,
    turn_id: int | None,
) -> None:
    current = await db.get(Playbook, recalled.id)
    if current is None or current.archived or current.revision != recalled.revision:
        raise _pause(
            "changed",
            "The playbook changed during this turn. Start a new turn to use the approved revision.",
        )
    if not await chat_policies.active(db, chat_id, turn_id):
        raise _pause(
            "access",
            "Chat Data access changed. Start a new turn after reviewing access.",
        )
    await check_references(db, recalled)
