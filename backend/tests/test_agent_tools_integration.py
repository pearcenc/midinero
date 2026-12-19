"""DB-enabled integration tests for the agent data tools.

Runs against ``MIDINERO_DATABASE_URL`` (the test DB) like
``tests/test_integration.py``. Covers the read tools (bounded, identifier-free),
the write-tool approval round-trip (approved commits / denied + timeout commit
nothing), audit rows, the ``tools_enabled`` toggle, and the outbox/broker
``event_stream`` merge. The write round-trips are driven **deterministically**
through :func:`chat_service.run_agent_response` with a scripted
``FunctionModel`` (no live provider), so AC.4's approve/deny/timeout paths run in
CI.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from conftest import configure_codex, delete_tables
from pydantic_ai import Agent
from pydantic_ai.messages import ToolReturnPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel
from sqlalchemy import select, text

import app.repositories as repo
import app.services as services
from app import clock, codex_profile
from app.agent_tools import list_dir, remember, run_bash_cmd, search_memories
from app.chat_grant import PendingApprovalBroker
from app.chat_service import ChatRuntime, run_agent_response
from app.config import settings
from app.db import SessionFactory
from app.main import app
from app.memory import MEMORY_SEARCH_HEADER
from app.models import (
    Account,
    ChatSession,
    ChatToolCall,
    Label,
    LedgerEntry,
    Memory,
    Payee,
)
from app.pyvisor_client import ComputeResult, InputFileUpload, compute_session_id
from app.sandbox_inputs import INPUT_DIRECTORY, InputFileMetadata
from app.tool_audit import ExactToolAuditCapability
from app.tool_runtime import AuditWriter, ChatDataRuntime, Outbox

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("MIDINERO_DATABASE_URL"),
        reason="MIDINERO_DATABASE_URL not set",
    ),
]


@pytest.fixture(autouse=True)
async def _clean_db() -> None:
    from app.db import engine

    async def clean() -> None:
        async with SessionFactory() as session:
            await delete_tables(
                session,
                (
                    "chat_tool_calls",
                    "chat_messages",
                    "chat_sessions",
                    "memories",
                    "ledger_occurrence_links",
                    "ledger_entry_links",
                    "recurring_occurrence_overrides",
                    "recurring_occurrences",
                    "recurring_items",
                    "payees",
                    "labels",
                    "ledger_import_overrides",
                    "transfers",
                    "ledger_entries",
                    "imports",
                    "import_batches",
                    "account_identifiers",
                    "accounts",
                ),
            )
            await session.commit()

    await clean()
    await engine.dispose()
    yield
    await clean()
    await engine.dispose()


@pytest.fixture
async def client():
    import httpx

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


# ---- helpers -----------------------------------------------------------------


async def _create_account(client, name="Checking", kind="checking") -> dict:
    resp = await client.post("/api/accounts", json={"name": name, "kind": kind})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _call_agent(tool_func, name, args, *, exact_audit=False):
    """A FunctionModel agent factory that first calls ``tool_func`` with ``args``
    then yields the tool's return value as text (AC.4 deterministic driver)."""

    async def stream_function(messages, agent_info):
        for msg in messages:
            for part in getattr(msg, "parts", []):
                if isinstance(part, ToolReturnPart):
                    yield part.model_response_str()
                    return
        yield {
            0: DeltaToolCall(name=name, json_args=json.dumps(args), tool_call_id="1")
        }

    def factory(tools_enabled=False):
        agent = Agent(
            FunctionModel(model_name="t", stream_function=stream_function),
            capabilities=[ExactToolAuditCapability()] if exact_audit else None,
        )
        agent.tool(tool_func)
        return agent

    factory.captured: dict = {}
    return factory


def _make_factory_with_capture(tool_func, name, args, capture):
    """A FunctionModel agent factory that calls ``tool_func`` with ``args`` and
    captures the user prompt it received (into ``capture["prompt"]``)."""

    async def stream_function(messages, agent_info):
        for msg in messages:
            for part in getattr(msg, "parts", []):
                if isinstance(part, ToolReturnPart):
                    yield part.model_response_str()
                    return
        for msg in messages:
            for part in getattr(msg, "parts", []):
                if hasattr(part, "content") and isinstance(
                    getattr(part, "content", None), str
                ):
                    capture["prompt"] = part.content
        yield {
            0: DeltaToolCall(name=name, json_args=json.dumps(args), tool_call_id="1")
        }

    def factory(tools_enabled=False):
        agent = Agent(FunctionModel(model_name="t", stream_function=stream_function))
        agent.tool(tool_func)
        return agent

    return factory


async def _read_chat_tool_calls(session_id: int) -> list[ChatToolCall]:
    async with SessionFactory() as session:
        result = await session.execute(
            select(ChatToolCall)
            .where(ChatToolCall.session_id == session_id)
            .order_by(ChatToolCall.id)
        )
        return list(result.scalars().all())


async def _ledger_entries(account_id: int) -> list[LedgerEntry]:
    async with SessionFactory() as session:
        result = await session.execute(
            select(LedgerEntry).where(LedgerEntry.account_id == account_id)
        )
        return list(result.scalars().all())


async def _ensure_chat_session(
    session_id: int, *, chat_session: ChatSession | None = None
) -> ChatSession:
    """Ensure a chat_sessions row exists (the audit FK target)."""
    async with SessionFactory() as session:
        if chat_session is None:
            chat_session = ChatSession(
                id=session_id, title="t", search_enabled=False, tools_enabled=True
            )
        await session.merge(chat_session)
        await session.commit()
    return chat_session


async def _drive(
    tool_func,
    name,
    args,
    session_id,
    decision,
    *,
    session=None,
    compute_client=None,
    financial_query=None,
    exact_audit=False,
    selected_rows=None,
):
    """Run a tool through run_agent_response and resolve its approval.

    ``decision`` is "approved" | "denied" | None (None => let it time out).
    Returns (events, frames_consumed).
    """
    outbox = Outbox()
    broker = PendingApprovalBroker(timeout_seconds=0.05 if decision is None else 60)
    audit = AuditWriter(session_factory=SessionFactory, session_id=session_id)
    compute_client = compute_client or _InputComputeClient()
    deps = ChatDataRuntime(
        session_factory=SessionFactory,
        settings=settings,
        session_id=session_id,
        approvals=broker,
        outbox=outbox,
        audit=audit,
        compute_enabled=True,
        compute_client=compute_client,
        pyvisor_session_id="chat-integration",
        **({"financial_query": financial_query} if financial_query else {}),
    )
    factory = _call_agent(tool_func, name, args, exact_audit=exact_audit)
    runtime = ChatRuntime(
        agent_factory=factory,
    )
    chat_session = await _ensure_chat_session(session_id, chat_session=session)

    frames: list[dict] = []

    async def consume():
        while True:
            frame = await outbox.get()
            if frame.get("type") == "_end":
                break
            if frame.get("type") == "approval_request" and decision is not None:
                selection = (
                    [frame["changes"]["selectionIds"][index] for index in selected_rows]
                    if selected_rows is not None
                    else None
                )
                assert broker.resolve(
                    frame["grantId"], decision, selection_ids=selection
                )
            frames.append(frame)

    consumer = asyncio.create_task(consume())
    events = [
        e
        async for e in run_agent_response(chat_session, [], "do it", runtime, deps=deps)
    ]
    # run_agent_response itself never pushes the outbox sentinel (that is
    # event_stream's job); close the outbox here so the consumer terminates.
    await outbox.put(outbox.end_sentinel())
    await consumer
    return events, frames


class _InputComputeClient:
    """In-process input-file transport used by DB integration tests."""

    def __init__(self) -> None:
        self.uploads: list[tuple[str, bytes]] = []

    async def upload_input_file(
        self, session_id: str, upload: InputFileUpload, **_kwargs: object
    ) -> InputFileMetadata:
        import hashlib

        content = b"".join([chunk async for chunk in upload.content])
        self.uploads.append((session_id, content))
        return InputFileMetadata(
            path=f"{INPUT_DIRECTORY}/{upload.filename}",
            row_count=upload.row_count,
            byte_count=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
        )

    async def run(
        self, _session_id: str, _command: str, _timeout: int
    ) -> ComputeResult:
        return ComputeResult(
            status="completed",
            exit_code=0,
            stdout="",
            stderr="",
            truncated=False,
            job_id="j1",
        )


# ---- read tools (AC.3) ---------------------------------------------------------


async def test_tool_accounts_no_identifiers(client) -> None:
    acc = await _create_account(client)
    resp = await client.post(
        f"/api/accounts/{acc['id']}/identifiers",
        json={
            "kind": "bank",
            "routing_number": "021000021",
            "account_number": "123456789",
        },
    )
    assert resp.status_code == 201, resp.text

    from app.agent_tools import list_accounts

    events, frames = await _drive(list_accounts, "list_accounts", {}, 1, None)
    assert any(f["type"] == "tool_result" for f in frames)
    # The tool's payload reached the model and contains NO identifiers.
    assert events  # a done event carrying the JSON summary
    rows = await _read_chat_tool_calls(1)
    assert len(rows) == 1
    assert rows[0].kind == "read"
    assert rows[0].executed is False
    # No approval was requested for a read.
    assert not any(f["type"] == "approval_request" for f in frames)


async def test_exact_audit_distinguishes_omitted_argument_from_explicit_null() -> None:
    from app.agent_tools import list_labels

    await _drive(list_labels, "list_labels", {}, 901, None, exact_audit=True)
    await _drive(list_labels, "list_labels", {"q": None}, 902, None, exact_audit=True)
    omitted = (await _read_chat_tool_calls(901))[0]
    explicit_null = (await _read_chat_tool_calls(902))[0]
    assert omitted.args == {}
    assert explicit_null.args == {"q": None}
    assert omitted.terminal_status == explicit_null.terminal_status == "succeeded"


async def test_schema_malformed_call_is_audited_before_pydantic_rejects_it() -> None:
    from app.agent_tools import list_labels

    events, _frames = await _drive(
        list_labels,
        "list_labels",
        {"q": {"invalid": "shape"}},
        903,
        None,
        exact_audit=True,
    )
    calls = await _read_chat_tool_calls(903)
    assert calls
    assert all(call.args == {"q": {"invalid": "shape"}} for call in calls)
    assert all(call.kind == "read" for call in calls)
    assert all(call.terminal_status == "invalid" for call in calls)
    assert all(call.error_code == "ValidationError" for call in calls)
    assert any(event["type"] == "error" for event in events)


async def test_query_financial_data_is_audited_exactly_and_never_requests_approval() -> (
    None
):
    from app.agent_tools import query_financial_data

    sql = "SELECT count(*) AS entries, sum(amount) AS total FROM ledger_entries"
    seen: list[str] = []

    async def fake_query(_settings, statement: str) -> str:
        seen.append(statement)
        return json.dumps(
            {
                "columns": [
                    {"name": "entries", "type": "int8"},
                    {"name": "total", "type": "numeric"},
                ],
                "rows": [[2, "10.20"]],
                "row_count": 1,
                "complete": True,
                "elapsed_ms": 2,
            }
        )

    events, frames = await _drive(
        query_financial_data,
        "query_financial_data",
        {"sql": sql},
        904,
        None,
        financial_query=fake_query,
        exact_audit=True,
    )
    assert seen == [sql]
    assert not any(frame["type"] == "approval_request" for frame in frames)
    assert any(event["type"] == "done" for event in events)
    calls = await _read_chat_tool_calls(904)
    assert len(calls) == 1
    assert calls[0].args == {"sql": sql}
    assert calls[0].kind == "read"
    assert calls[0].executed is False
    assert calls[0].terminal_status == "succeeded"


async def test_tool_read_forecast(client) -> None:
    acc = await _create_account(client, "Checking", "checking")
    resp = await client.post(
        f"/api/accounts/{acc['id']}/ledger",
        json={
            "date": "2026-01-01",
            "amount": "1000.00",
            "kind": "deposit",
            "payee": "Pay",
        },
    )
    assert resp.status_code == 201, resp.text

    from app.agent_tools import read_forecast

    today = clock.today()
    payee = await client.post("/api/payees", json={"name": "Synthetic overdue"})
    created = await client.post(
        "/api/recurring",
        json={
            "kind": "bill",
            "payee_id": payee.json()["id"],
            "account_id": acc["id"],
            "amount": "0.10",
            "frequency": "weekly",
            "next_date": (today - timedelta(days=15)).isoformat(),
        },
    )
    assert created.status_code == 201
    compute = _InputComputeClient()
    args = {"start": today.isoformat(), "end": (today + timedelta(days=30)).isoformat()}
    events, _frames = await _drive(
        read_forecast, "read_forecast", args, 1, None, compute_client=compute
    )
    done = [e for e in events if e["type"] == "done"]
    assert done
    forecast = json.loads(done[0]["content"])
    assert forecast["span"]["start"] == today.isoformat()
    assert forecast["account_count"] == 1
    assert forecast["input"]["path"].startswith("/workspace/inputs/forecast_")
    # The summary reports rows per record type so the caller can see what the
    # export it just asked for is actually made of (#0233).
    assert set(forecast["row_counts"]) == {"transaction", "daily_balance"}
    assert forecast["row_counts"]["daily_balance"] == 31
    assert forecast["row_count"] == sum(forecast["row_counts"].values())

    exported = [json.loads(line) for line in compute.uploads[0][1].splitlines()]
    api = (await client.get("/api/forecast", params=args)).json()
    assert [
        {k: v for k, v in row.items() if k != "record_type"}
        for row in exported
        if row["record_type"] == "transaction"
    ] == api["transactions"]
    overdue = [
        row
        for row in exported
        if row["record_type"] == "transaction" and row["due_date"] < today.isoformat()
    ]
    assert len(overdue) == 3
    assert all(row["projection_date"] == today.isoformat() for row in overdue)


async def test_tool_read_forecast_transactions_only_drops_daily_balances(
    client,
) -> None:
    acc = await _create_account(client, "Checking", "checking")
    assert acc["id"]

    from app.agent_tools import read_forecast

    today = clock.today()
    args = {
        "start": today.isoformat(),
        "end": (today + timedelta(days=30)).isoformat(),
        "record_types": ["transaction"],
    }
    events, _frames = await _drive(read_forecast, "read_forecast", args, 1, None)
    forecast = json.loads([e for e in events if e["type"] == "done"][0]["content"])
    assert forecast["row_counts"] == {"transaction": 0}
    assert forecast["row_count"] == 0


async def test_tool_read_forecast_refuses_an_over_bound_export(client) -> None:
    from app.agent_tools import MAX_FORECAST_EXPORT_ROWS, read_forecast

    # One daily-balance row per account per day: enough accounts and days and
    # the export passes the ceiling, which is the production shape that stalled
    # sessions 97 and 98 (#0233).
    accounts = [
        await _create_account(client, f"Checking {index}", "checking")
        for index in range(6)
    ]
    assert len(accounts) == 6
    today = clock.today()
    args = {
        "start": today.isoformat(),
        "end": (today + timedelta(days=364)).isoformat(),
    }
    events, _frames = await _drive(read_forecast, "read_forecast", args, 1, None)
    forecast = json.loads([e for e in events if e["type"] == "done"][0]["content"])
    assert "input" not in forecast
    assert str(MAX_FORECAST_EXPORT_ROWS) in forecast["error"]
    assert forecast["row_counts"]["daily_balance"] == 6 * 365
    assert "record_types" in forecast["guidance"]


async def test_tool_read_forecast_rejects_an_unknown_record_type(client) -> None:
    from app.agent_tools import read_forecast

    today = clock.today()
    args = {
        "start": today.isoformat(),
        "end": today.isoformat(),
        "record_types": ["balances"],
    }
    events, _frames = await _drive(read_forecast, "read_forecast", args, 1, None)
    forecast = json.loads([e for e in events if e["type"] == "done"][0]["content"])
    assert "record_types" in forecast["error"]


# ---- write tools (AC.4/AC.5/AC.7) --------------------------------------------


async def test_write_rejected_before_approval_self_transfer(client) -> None:
    acc = await _create_account(client)
    from app.agent_tools import create_ledger_entry

    # Self-transfer must be refused by the pure gate before any approval.
    args = {
        "account_id": acc["id"],
        "date": "2026-01-01",
        "amount": "10.00",
        "kind": "transfer",
        "to_account_id": acc["id"],
    }
    events, frames = await _drive(
        create_ledger_entry, "create_ledger_entry", args, 1, "approved"
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "refused" in done["content"]
    # No approval request was emitted and nothing was written.
    assert not any(f["type"] == "approval_request" for f in frames)
    assert await _ledger_entries(acc["id"]) == []


async def test_write_approved_commits(client) -> None:
    acc = await _create_account(client)
    from app.agent_tools import create_ledger_entry

    args = {
        "account_id": acc["id"],
        "date": "2026-01-10",
        "amount": "25.00",
        "kind": "manual",
        "payee": "Coffee",
    }
    events, frames = await _drive(
        create_ledger_entry, "create_ledger_entry", args, 1, "approved"
    )
    assert any(f["type"] == "approval_request" for f in frames)
    assert any(f["type"] == "tool_result" and f.get("approved") for f in frames)
    entries = await _ledger_entries(acc["id"])
    assert len(entries) == 1
    assert str(entries[0].amount) == "25.00"
    # Audit: write approved + executed.
    rows = await _read_chat_tool_calls(1)
    assert len(rows) == 1
    assert rows[0].kind == "write"
    assert rows[0].human_decision == "approval"
    assert rows[0].executed is True


async def test_write_denied_no_write(client) -> None:
    acc = await _create_account(client)
    from app.agent_tools import create_ledger_entry

    args = {
        "account_id": acc["id"],
        "date": "2026-01-10",
        "amount": "25.00",
        "kind": "manual",
        "payee": "Coffee",
    }
    events, _frames = await _drive(
        create_ledger_entry, "create_ledger_entry", args, 1, "denied"
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "denied" in done["content"]
    assert await _ledger_entries(acc["id"]) == []
    rows = await _read_chat_tool_calls(1)
    assert rows[0].human_decision == "denied"
    assert rows[0].executed is False


async def test_turn_stops_after_write_denied(client) -> None:
    """A user deny aborts the turn: the agent is not asked to continue, so it
    cannot re-read data it already has or re-propose a write, and the reply asks
    the user what to do next (vs. the old "went back to work" loop)."""
    acc = await _create_account(client)
    from app.agent_tools import create_ledger_entry, list_accounts

    write_args = {
        "account_id": acc["id"],
        "date": "2026-01-10",
        "amount": "25.00",
        "kind": "manual",
        "payee": "Coffee",
    }
    capture: dict = {}

    async def stream_function(messages, agent_info):
        capture.setdefault("calls", 0)
        capture["calls"] += 1
        for msg in messages:
            for part in getattr(msg, "parts", []):
                if isinstance(part, ToolReturnPart):
                    # Only reachable if the agent kept running after the deny and
                    # "went back to work" — with stop-after-deny this never fires.
                    yield {
                        0: DeltaToolCall(
                            name="list_accounts",
                            json_args="{}",
                            tool_call_id="2",
                        )
                    }
                    return
        yield {
            0: DeltaToolCall(
                name="create_ledger_entry",
                json_args=json.dumps(write_args),
                tool_call_id="1",
            )
        }

    def factory(tools_enabled=False):
        agent = Agent(FunctionModel(model_name="t", stream_function=stream_function))
        agent.tool(create_ledger_entry)
        agent.tool(list_accounts)
        return agent

    outbox = Outbox()
    broker = PendingApprovalBroker(timeout_seconds=60)
    audit = AuditWriter(session_factory=SessionFactory, session_id=1)
    deps = ChatDataRuntime(
        session_factory=SessionFactory,
        settings=settings,
        session_id=1,
        approvals=broker,
        outbox=outbox,
        audit=audit,
    )
    runtime = ChatRuntime(
        agent_factory=factory,
    )
    chat_session = await _ensure_chat_session(1)

    frames: list[dict] = []

    async def consume():
        while True:
            f = await outbox.get()
            if f.get("type") == "_end":
                break
            if f.get("type") == "approval_request":
                broker.resolve(f["grantId"], "denied")
            frames.append(f)

    consumer = asyncio.create_task(consume())
    events = [
        e
        async for e in run_agent_response(chat_session, [], "do it", runtime, deps=deps)
    ]
    await outbox.put(outbox.end_sentinel())
    await consumer

    done = [e for e in events if e["type"] == "done"][0]
    assert "denied" in done["content"]
    assert "next" in done["content"]
    # The turn stopped after the deny: the model was never invoked a second time
    # (so it could not re-read), and the queued read tool never ran.
    assert capture["calls"] == 1
    rows = await _read_chat_tool_calls(1)
    assert [r.tool_name for r in rows] == ["create_ledger_entry"]
    assert await _ledger_entries(acc["id"]) == []


async def test_write_timeout_no_write(client) -> None:
    acc = await _create_account(client)
    from app.agent_tools import create_ledger_entry

    args = {
        "account_id": acc["id"],
        "date": "2026-01-10",
        "amount": "25.00",
        "kind": "manual",
        "payee": "Coffee",
    }
    events, _frames = await _drive(
        create_ledger_entry, "create_ledger_entry", args, 1, None
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "timed out" in done["content"]
    assert await _ledger_entries(acc["id"]) == []
    rows = await _read_chat_tool_calls(1)
    assert rows[0].human_decision == "timeout"
    assert rows[0].executed is False


async def test_write_approved_later_no_timeout_executes(client) -> None:
    """A write approved *later* (no approval timeout — "approve whenever") still
    executes: the in-process grant does not expire, so a user who steps away can
    come back and approve, and the agent action then continues."""
    acc = await _create_account(client)
    from app.agent_tools import create_ledger_entry

    args = {
        "account_id": acc["id"],
        "date": "2026-01-10",
        "amount": "25.00",
        "kind": "manual",
        "payee": "Coffee",
    }

    outbox = Outbox()
    broker = PendingApprovalBroker(timeout_seconds=None)
    audit = AuditWriter(session_factory=SessionFactory, session_id=1)
    deps = ChatDataRuntime(
        session_factory=SessionFactory,
        settings=settings,
        session_id=1,
        approvals=broker,
        outbox=outbox,
        audit=audit,
    )
    factory = _call_agent(create_ledger_entry, "create_ledger_entry", args)
    runtime = ChatRuntime(
        agent_factory=factory,
    )
    chat = await _ensure_chat_session(1)

    frames: list[dict] = []

    async def consume() -> None:
        while True:
            frame = await outbox.get()
            if frame.get("type") == "_end":
                break
            frames.append(frame)
            # Approve only after a delay (simulates the user returning later),
            # rather than the immediate/auto resolution.
            if frame.get("type") == "approval_request":
                await asyncio.sleep(0.05)
                broker.resolve(frame["grantId"], "approved")

    consumer = asyncio.create_task(consume())
    events = [
        e async for e in run_agent_response(chat, [], "do it", runtime, deps=deps)
    ]
    await outbox.put(outbox.end_sentinel())
    await consumer

    assert any(f["type"] == "approval_request" for f in frames)
    # The write executed despite the late approval (no expiry).
    assert any(f["type"] == "tool_result" and f.get("approved") for f in frames)
    entries = await _ledger_entries(acc["id"])
    assert len(entries) == 1 and str(entries[0].amount) == "25.00"
    rows = await _read_chat_tool_calls(1)
    assert rows[0].executed is True
    assert events[-1]["type"] == "done"


async def test_write_non_bank_recurring_refused_before_approval(client) -> None:
    # A credit card cannot host a recurring series: refused before approval.
    card = await _create_account(client, "Card", "credit")
    from app.agent_tools import create_recurring

    args = {
        "kind": "bill",
        "payee_id": 1,
        "account_id": card["id"],
        "amount": "40.00",
        "frequency": "monthly",
        "next_date": "2026-02-01",
    }
    events, frames = await _drive(
        create_recurring, "create_recurring", args, 1, "approved"
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert any(s in done["content"] for s in ("bank account", "refused"))
    assert not any(f["type"] == "approval_request" for f in frames)


async def test_tool_audit_rows_read_and_write(client) -> None:
    acc = await _create_account(client)
    from app.agent_tools import create_ledger_entry, list_accounts

    await _drive(list_accounts, "list_accounts", {}, 1, None)
    args = {
        "account_id": acc["id"],
        "date": "2026-01-10",
        "amount": "9.00",
        "kind": "deposit",
        "payee": "Refund",
    }
    await _drive(create_ledger_entry, "create_ledger_entry", args, 1, "approved")
    rows = await _read_chat_tool_calls(1)
    assert {r.kind for r in rows} == {"read", "write"}
    read_row = next(r for r in rows if r.kind == "read")
    assert read_row.executed is False and read_row.human_decision == "none"
    write_row = next(r for r in rows if r.kind == "write")
    assert write_row.executed is True and write_row.human_decision == "approval"


# ---- tools_enabled toggle (AC.6) ---------------------------------------------


async def test_tools_enabled_persists_via_patch(client, monkeypatch) -> None:
    configure_codex(monkeypatch)
    resp = await client.post("/api/chat/sessions", json={})
    assert resp.status_code == 201, resp.text
    sid = resp.json()["id"]
    assert resp.json()["tools_enabled"] is True

    resp = await client.patch(
        f"/api/chat/sessions/{sid}", json={"tools_enabled": False}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["tools_enabled"] is False

    resp = await client.get("/api/chat/sessions")
    assert resp.status_code == 200
    sessions = [s for s in resp.json() if s["id"] == sid]
    assert sessions[0]["tools_enabled"] is False


async def test_create_chat_session_returns_503_when_agent_unconfigured(
    client, monkeypatch
) -> None:
    # conftest's CODEX_HOME is empty; the 503 says what is missing (#0326).
    response = await client.post("/api/chat/sessions", json={})
    assert response.status_code == 503
    assert response.json() == {
        "detail": (
            "AI chat is not configured: no Codex profile at "
            f"{codex_profile.codex_home()}; sign in under Settings › AI capabilities, or run "
            "`codex login`, then retry."
        )
    }


# ---- the provider's hosted search (#0329) ------------------------------------


def _search_session(
    session_id: int, monkeypatch: pytest.MonkeyPatch, *responses, seen
) -> ChatDataRuntime:
    """A search-on data session whose model talks to a faked Responses stream."""
    import fake_responses  # noqa: PLC0415

    from app import llm  # noqa: PLC0415

    configure_codex(monkeypatch)
    real = llm.model_for
    transport = fake_responses.transport(*responses, seen=seen)
    monkeypatch.setattr(
        llm,
        "model_for",
        lambda provider, name, **kwargs: real(
            provider, name, **kwargs, transport=transport
        ),
    )
    return ChatDataRuntime(
        session_factory=SessionFactory,
        settings=settings,
        session_id=session_id,
        approvals=PendingApprovalBroker(timeout_seconds=60),
        outbox=Outbox(),
        audit=AuditWriter(session_factory=SessionFactory, session_id=session_id),
        search_enabled=True,
    )


async def _run_search_turn(
    session: ChatSession, deps: ChatDataRuntime, text: str
) -> tuple[list[dict], list[dict]]:
    frames: list[dict] = []

    async def consume():
        while True:
            frame = await deps.outbox.get()
            if frame.get("type") == "_end":
                break
            frames.append(frame)

    consumer = asyncio.create_task(consume())
    events = [
        e async for e in run_agent_response(session, [], text, ChatRuntime(), deps=deps)
    ]
    await deps.outbox.put(deps.outbox.end_sentinel())
    await consumer
    return events, frames


async def test_a_provider_search_is_attached_audited_and_streamed(
    client, monkeypatch
) -> None:
    """The search tool rides on the request; the provider's call is read back."""
    import fake_responses  # noqa: PLC0415

    session = await _ensure_chat_session(
        7, chat_session=ChatSession(id=7, tools_enabled=True, search_enabled=True)
    )
    seen: list = []
    deps = _search_session(
        7,
        monkeypatch,
        [
            fake_responses.search_call("used F-150 price"),
            fake_responses.message("About $30,000 (kbb.com)."),
        ],
        seen=seen,
    )
    events, frames = await _run_search_turn(session, deps, "Who makes the F-150?")

    # A searched answer is the answer, not intermediate work (#0329).
    assert [e["content"] for e in events if e["type"] == "done"] == [
        "About $30,000 (kbb.com)."
    ]
    body = json.loads(seen[0].content)
    # The shape Codex sends; off means the provider's cached index (#0329).
    assert {"type": "web_search", "external_web_access": False} in [
        {k: v for k, v in tool.items() if k in {"type", "external_web_access"}}
        for tool in body["tools"]
        if tool["type"] == "web_search"
    ]
    start = next(f for f in frames if f["type"] == "tool" and f["tool"] == "web_search")
    assert start["args"] == {"type": "search", "query": "used F-150 price"}
    assert any(
        f["type"] == "tool_result" and f["tool"] == "web_search" and f["ok"] is True
        for f in frames
    )
    assert deps.web_search_calls == 1
    # Audited as a read; a search never requires approval.
    rows = await _read_chat_tool_calls(7)
    row = next(r for r in rows if r.tool_name == "web_search")
    assert row.kind == "search" and row.human_decision == "none"
    assert row.args == {"type": "search", "query": "used F-150 price"}
    assert row.terminal_status == "succeeded"


async def test_a_turn_stops_carrying_search_at_its_bound(
    client, monkeypatch, stored_settings
) -> None:
    import fake_responses  # noqa: PLC0415

    stored_settings(web_search_max_uses=1, web_search_live=True)
    session = await _ensure_chat_session(
        8, chat_session=ChatSession(id=8, tools_enabled=True, search_enabled=True)
    )
    seen: list = []
    deps = _search_session(
        8,
        monkeypatch,
        [
            fake_responses.search_call("acme hardware"),
            fake_responses.function_call("list_labels", {}),
        ],
        [fake_responses.message("Acme is a hardware store.")],
        seen=seen,
    )
    await _run_search_turn(session, deps, "What is Acme?")

    first, second = (json.loads(request.content) for request in seen)
    searches = [t for t in first["tools"] if t["type"] == "web_search"]
    assert searches and searches[0]["external_web_access"] is True
    # One search spent the turn's bound, so the next request carries none.
    assert not [t for t in second["tools"] if t["type"] == "web_search"]


async def test_a_failed_provider_search_is_reported_not_raised(
    client, monkeypatch
) -> None:
    import fake_responses  # noqa: PLC0415

    session = await _ensure_chat_session(
        89, chat_session=ChatSession(id=89, tools_enabled=True, search_enabled=True)
    )
    deps = _search_session(
        89,
        monkeypatch,
        [
            fake_responses.search_call("q", status="failed"),
            fake_responses.message("I could not search."),
        ],
        seen=[],
    )
    events, frames = await _run_search_turn(session, deps, "Look this up")

    assert any(e["type"] == "done" for e in events)
    assert any(
        f["type"] == "tool_result" and f["tool"] == "web_search" and f["ok"] is False
        for f in frames
    )
    row = next(
        r for r in await _read_chat_tool_calls(89) if r.tool_name == "web_search"
    )
    assert (row.terminal_status, row.error_code) == ("failed", "failed")


# ---- outbox sentinel-close + independent drain -------------------------------


async def test_outbox_sentinel_and_independent_drain() -> None:
    """A single consumer drains tool/approval frames pushed by an independent
    producer and closes on the sentinel — the no-deadlock property that lets a
    suspended write-tool approval still be delivered."""
    outbox = Outbox()
    broker = PendingApprovalBroker(timeout_seconds=60)
    grant_id = broker.new_grant_id()
    from app.chat_grant import ApprovalProposal

    broker.register(
        grant_id,
        ApprovalProposal(
            grant_id=grant_id, tool="create_ledger_entry", description="d"
        ),
    )
    # Simulate a write tool pushing tool + approval_request + tool_result, then
    # the agent task closing the outbox with the sentinel.
    await outbox.put({"type": "tool", "tool": "create_ledger_entry", "kind": "write"})
    await outbox.put(
        {
            "type": "approval_request",
            "grantId": grant_id,
            "tool": "create_ledger_entry",
            "description": "d",
        }
    )
    await outbox.put({"type": "tool_result", "tool": "create_ledger_entry", "ok": True})
    await outbox.put(outbox.end_sentinel())

    frames: list[dict] = []
    while True:
        frame = await outbox.get()
        if frame.get("type") == "_end":
            break
        frames.append(frame)
        if frame.get("type") == "approval_request":
            assert broker.resolve(frame["grantId"], "approved") is True

    assert [f["type"] for f in frames] == ["tool", "approval_request", "tool_result"]
    # Grant that was resolved mid-drain is returned to the awaiting tool.
    assert await broker.await_decision(grant_id) == "approved"


# ---- remaining tool coverage (AC.3/AC.4/AC.7) --------------------------------


async def _create_payee(name: str = "ACME") -> int:
    async with SessionFactory() as session:
        payee = await repo.create_payee(session, name)
        await session.commit()
        return payee.id


async def _create_recurring(account_id: int, payee_id: int) -> int:
    from datetime import date as _date

    async with SessionFactory() as session:
        item = await services.create_recurring(
            session,
            kind="bill",
            payee_id=payee_id,
            account_id=account_id,
            amount="40.00",
            frequency="monthly",
            next_date=_date(2026, 3, 1),
            remaining_count=None,
            memo=None,
            label_id=None,
        )
        await session.commit()
        return item.id


async def test_tool_get_account_and_not_found(client) -> None:
    acc = await _create_account(client)
    from app.agent_tools import get_account

    events, _f = await _drive(
        get_account, "get_account", {"account_id": acc["id"]}, 1, None
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert str(acc["id"]) in done["content"]

    events, _f = await _drive(
        get_account, "get_account", {"account_id": 99999}, 1, None
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "not found" in done["content"]


async def test_tool_list_recurring_and_read(client) -> None:
    acc = await _create_account(client)
    payee_id = await _create_payee()
    await _create_recurring(acc["id"], payee_id)

    from app.agent_tools import list_recurring

    events, _f = await _drive(
        list_recurring, "list_recurring", {"kind": "bill"}, 1, None
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "/workspace/inputs/recurring_" in done["content"]
    assert "ACME" not in done["content"] and "40.00" not in done["content"]


async def test_tool_create_recurring_approved(client) -> None:
    acc = await _create_account(client)
    payee_id = await _create_payee()
    from app.agent_tools import create_recurring

    args = {
        "kind": "bill",
        "payee_id": payee_id,
        "account_id": acc["id"],
        "amount": "55.00",
        "frequency": "monthly",
        "next_date": "2026-04-01",
    }
    events, frames = await _drive(
        create_recurring, "create_recurring", args, 1, "approved"
    )
    assert any(f["type"] == "approval_request" for f in frames)
    assert any(f["type"] == "tool_result" and f.get("approved") for f in frames)
    # A bill series now exists.
    async with SessionFactory() as session:
        from app.models import RecurringItem

        result = await session.execute(select(RecurringItem))
        assert len(list(result.scalars().all())) == 1


async def test_tool_update_ledger_entry_approved(client) -> None:
    acc = await _create_account(client)
    resp = await client.post(
        f"/api/accounts/{acc['id']}/ledger",
        json={
            "date": "2026-01-05",
            "amount": "10.00",
            "kind": "manual",
            "payee": "Old",
        },
    )
    entry_id = resp.json()["id"]
    from app.agent_tools import update_ledger_entry

    args = {
        "account_id": acc["id"],
        "entry_id": entry_id,
        "amount": "99.00",
        "payee": "New",
    }
    events, frames = await _drive(
        update_ledger_entry, "update_ledger_entry", args, 1, "approved"
    )
    assert any(f["type"] == "tool_result" and f.get("approved") for f in frames)
    entries = await _ledger_entries(acc["id"])
    assert str(entries[0].amount) == "99.00"
    assert entries[0].payee == "New"
    # The approval card carries a structured before→after change table with
    # column headers, so the chat UI can render each field change as a row.
    req = [f for f in frames if f["type"] == "approval_request"][0]
    assert req["changes"]["columns"] == ["Field", "Before", "After"]
    assert ["payee", "Old", "New"] in req["changes"]["rows"]
    assert ["amount", "10.00", "99.00"] in req["changes"]["rows"]


async def test_tool_delete_ledger_entry_approved(client) -> None:
    acc = await _create_account(client)
    resp = await client.post(
        f"/api/accounts/{acc['id']}/ledger",
        json={"date": "2026-01-05", "amount": "10.00", "kind": "manual", "payee": "X"},
    )
    entry_id = resp.json()["id"]
    from app.agent_tools import delete_ledger_entry

    args = {"account_id": acc["id"], "entry_id": entry_id}
    events, frames = await _drive(
        delete_ledger_entry, "delete_ledger_entry", args, 1, "approved"
    )
    assert await _ledger_entries(acc["id"]) == []


async def test_tool_update_recurring_approved(client) -> None:
    acc = await _create_account(client)
    payee_id = await _create_payee()
    item_id = await _create_recurring(acc["id"], payee_id)
    from app.agent_tools import update_recurring

    args = {"item_id": item_id, "amount": "77.00"}
    events, frames = await _drive(
        update_recurring, "update_recurring", args, 1, "approved"
    )
    assert any(f["type"] == "tool_result" and f.get("approved") for f in frames)
    async with SessionFactory() as session:
        from app.models import RecurringItem

        item = await session.get(RecurringItem, item_id)
        assert str(item.amount) == "77.00"


async def test_tool_enter_and_skip_recurring_approved(client) -> None:
    acc = await _create_account(client)
    payee_id = await _create_payee("Netflix")
    item_id = await _create_recurring(acc["id"], payee_id)
    from app.agent_tools import enter_recurring, skip_recurring

    args = {
        "item_id": item_id,
        "account_id": acc["id"],
        "date": "2026-03-01",
        "amount": "40.00",
        "payee_id": payee_id,
    }
    events, frames = await _drive(
        enter_recurring, "enter_recurring", args, 1, "approved"
    )
    assert any(f["type"] == "tool_result" and f.get("approved") for f in frames)
    # Entered -> a ledger row exists.
    assert await _ledger_entries(acc["id"])

    # Skip the (next) occurrence.
    args2 = {"item_id": item_id, "mode": "earliest"}
    events, frames = await _drive(
        skip_recurring, "skip_recurring", args2, 1, "approved"
    )
    assert any(f["type"] == "tool_result" and f.get("approved") for f in frames)


async def test_skip_recurring_card_names_bill_and_occurrence(
    client, monkeypatch
) -> None:
    """The skip card names the payee and lists each occurrence to skip (#0451)."""
    monkeypatch.setattr(clock, "today", lambda: date(2026, 4, 15))
    acc = await _create_account(client, name="Checking")
    payee_id = await _create_payee("Netflix")
    item_id = await _create_recurring(acc["id"], payee_id)
    from app.agent_tools import skip_recurring

    _events, frames = await _drive(
        skip_recurring,
        "skip_recurring",
        {"item_id": item_id, "mode": "overdue"},
        1,
        "denied",
    )
    req = [f for f in frames if f["type"] == "approval_request"][0]
    assert "'Netflix'" in req["description"]
    assert "2026-03-01 to 2026-04-01" in req["description"]
    assert req["changes"]["columns"] == ["Skip", "Account", "Due", "Amount"]
    assert req["changes"]["rows"] == [
        ["Netflix", "Checking", "2026-03-01", "-$40.00"],
        ["Netflix", "Checking", "2026-04-01", "-$40.00"],
    ]


async def test_skip_recurring_card_shows_matched_transaction(client) -> None:
    """A matched_entry_id puts the bill and the transaction side by side (#0451)."""
    acc = await _create_account(client, name="Checking")
    card = await _create_account(client, name="Visa", kind="credit")
    resp = await client.post(
        f"/api/accounts/{card['id']}/ledger",
        json={
            "date": "2026-02-27",
            "amount": "-40.00",
            "kind": "manual",
            "payee": "NETFLIX.COM",
            "memo": "streaming",
        },
    )
    entry_id = resp.json()["id"]
    payee_id = await _create_payee("Netflix")
    item_id = await _create_recurring(acc["id"], payee_id)
    from app.agent_tools import skip_recurring

    _events, frames = await _drive(
        skip_recurring,
        "skip_recurring",
        {"item_id": item_id, "mode": "earliest", "matched_entry_id": entry_id},
        1,
        "approved",
    )
    req = [f for f in frames if f["type"] == "approval_request"][0]
    assert req["changes"]["columns"] == ["", "Bill to skip", "Matched transaction"]
    assert req["changes"]["rows"] == [
        ["Payee", "Netflix", "NETFLIX.COM"],
        ["Account", "Checking", "Visa"],
        ["Date", "2026-03-01", "2026-02-27"],
        ["Amount", "-$40.00", "-$40.00"],
        ["Memo", "", "streaming"],
    ]
    assert any(f["type"] == "tool_result" and f.get("approved") for f in frames)


async def test_skip_recurring_refuses_bad_match(client) -> None:
    """A missing matched entry, or one with mode=overdue, never reaches approval."""
    acc = await _create_account(client)
    item_id = await _create_recurring(acc["id"], await _create_payee())
    from app.agent_tools import skip_recurring

    for args, reason in (
        (
            {"item_id": item_id, "mode": "earliest", "matched_entry_id": 9999},
            "matched ledger entry not found",
        ),
        (
            {"item_id": item_id, "mode": "overdue", "matched_entry_id": 9999},
            "requires mode 'earliest'",
        ),
    ):
        events, frames = await _drive(
            skip_recurring, "skip_recurring", args, 1, "approved"
        )
        done = [e for e in events if e["type"] == "done"][0]
        assert reason in done["content"]
        assert not any(f["type"] == "approval_request" for f in frames)


async def test_tool_soft_delete_recurring_approved(client) -> None:
    acc = await _create_account(client)
    payee_id = await _create_payee()
    item_id = await _create_recurring(acc["id"], payee_id)
    from app.agent_tools import soft_delete_recurring

    args = {"item_id": item_id}
    events, frames = await _drive(
        soft_delete_recurring, "soft_delete_recurring", args, 1, "approved"
    )
    assert any(f["type"] == "tool_result" and f.get("approved") for f in frames)
    async with SessionFactory() as session:
        from app.models import RecurringItem

        item = await session.get(RecurringItem, item_id)
        assert item.active is False


async def test_tool_judge_unsafe_refuses(client) -> None:
    """An unsafe safety-judge verdict refuses the write before approval."""
    acc = await _create_account(client)
    from app.agent_tools import create_ledger_entry

    async def _judge_unsafe(proposal):
        return "unsafe"

    args = {
        "account_id": acc["id"],
        "date": "2026-01-01",
        "amount": "5.00",
        "kind": "manual",
        "payee": "B",
    }
    outbox = Outbox()
    broker = PendingApprovalBroker(timeout_seconds=60)
    audit = AuditWriter(session_factory=SessionFactory, session_id=11)
    deps = ChatDataRuntime(
        session_factory=SessionFactory,
        settings=settings,
        session_id=11,
        approvals=broker,
        outbox=outbox,
        audit=audit,
        safety_judge=_judge_unsafe,
    )
    session = await _ensure_chat_session(11)
    runtime = ChatRuntime(
        agent_factory=_call_agent(create_ledger_entry, "create_ledger_entry", args),
    )
    events = [
        e async for e in run_agent_response(session, [], "do", runtime, deps=deps)
    ]
    done = [e for e in events if e["type"] == "done"][0]
    assert "refused" in done["content"]
    assert await _ledger_entries(acc["id"]) == []


async def test_tool_transfer_approved(client) -> None:
    acc = await _create_account(client)
    to = await _create_account(client, "Savings", "savings")
    from app.agent_tools import create_ledger_entry

    args = {
        "account_id": acc["id"],
        "date": "2026-02-01",
        "amount": "50.00",
        "kind": "transfer",
        "to_account_id": to["id"],
        "payee": "Move",
    }
    events, frames = await _drive(
        create_ledger_entry, "create_ledger_entry", args, 1, "approved"
    )
    assert any(f["type"] == "tool_result" and f.get("approved") for f in frames)
    # Both transfer legs plus the link exist.
    from app.models import Transfer

    async with SessionFactory() as session:
        result = await session.execute(select(Transfer))
        assert len(list(result.scalars().all())) == 1


async def test_tool_execute_failure_records_not_executed(client) -> None:
    acc = await _create_account(client)
    from app.agent_tools import create_recurring

    # A nonexistent payee_id clears the gate + prevalidation but fails on execute.
    args = {
        "kind": "bill",
        "payee_id": 999999,
        "account_id": acc["id"],
        "amount": "10.00",
        "frequency": "monthly",
        "next_date": "2026-05-01",
    }
    events, _frames = await _drive(
        create_recurring, "create_recurring", args, 1, "approved"
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "failed" in done["content"]
    rows = await _read_chat_tool_calls(1)
    assert rows[-1].human_decision == "approval" and rows[-1].executed is False


async def test_prevalidate_account_not_found_refuses(client) -> None:
    from app.agent_tools import create_ledger_entry

    args = {
        "account_id": 9999,
        "date": "2026-01-01",
        "amount": "1.00",
        "kind": "manual",
        "payee": "X",
    }
    events, frames = await _drive(
        create_ledger_entry, "create_ledger_entry", args, 1, "approved"
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "not found" in done["content"]
    assert not any(f["type"] == "approval_request" for f in frames)


async def test_prevalidate_transfer_to_not_found_refuses(client) -> None:
    acc = await _create_account(client)
    from app.agent_tools import create_ledger_entry

    args = {
        "account_id": acc["id"],
        "date": "2026-01-01",
        "amount": "1.00",
        "kind": "transfer",
        "to_account_id": 88888,
    }
    events, frames = await _drive(
        create_ledger_entry, "create_ledger_entry", args, 1, "approved"
    )
    assert not any(f["type"] == "approval_request" for f in frames)
    # No ledger rows were written.
    assert await _ledger_entries(acc["id"]) == []


async def test_tool_statement_fields_and_no_identifiers(client) -> None:
    acc = await _create_account(client, "Card", "credit")
    async with SessionFactory() as session:
        acct = await session.get(Account, acc["id"])
        acct.statement_balance = Decimal("-500.00")
        acct.statement_balance_asof = date(2026, 1, 1)
        await session.commit()
    from app.agent_tools import get_account

    events, _f = await _drive(
        get_account, "get_account", {"account_id": acc["id"]}, 1, None
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "-500.00" in done["content"]
    assert "account_number" not in done["content"]


async def test_tool_missing_target_error_paths(client) -> None:
    acc = await _create_account(client)
    from app.agent_tools import (
        delete_ledger_entry,
        enter_recurring,
        skip_recurring,
        soft_delete_recurring,
        update_ledger_entry,
        update_recurring,
    )

    # Prevalidation catches a missing target before approval.
    events, frames = await _drive(
        update_ledger_entry,
        "update_ledger_entry",
        {"account_id": acc["id"], "entry_id": 9999, "amount": "5"},
        1,
        "approved",
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "not found" in done["content"]
    assert not any(f["type"] == "approval_request" for f in frames)

    events, frames = await _drive(
        update_recurring,
        "update_recurring",
        {"item_id": 9999, "amount": "5"},
        1,
        "approved",
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "not found" in done["content"]
    assert not any(f["type"] == "approval_request" for f in frames)

    # Exact reviews with missing targets stop before the approval request.
    for tool, name, args in (
        (
            delete_ledger_entry,
            "delete_ledger_entry",
            {"account_id": acc["id"], "entry_id": 9999},
        ),
        (
            enter_recurring,
            "enter_recurring",
            {
                "item_id": 9999,
                "account_id": acc["id"],
                "date": "2026-01-01",
                "amount": "5",
                "payee_id": 1,
            },
        ),
        (skip_recurring, "skip_recurring", {"item_id": 9999, "mode": "earliest"}),
    ):
        events, frames = await _drive(tool, name, args, 1, "approved")
        done = [e for e in events if e["type"] == "done"][0]
        assert "not found" in done["content"], (name, done["content"])
        assert not any(f["type"] == "approval_request" for f in frames)

    events, frames = await _drive(
        soft_delete_recurring, "soft_delete_recurring", {"item_id": 9999}, 1, "approved"
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "failed" in done["content"]
    assert any(f["type"] == "approval_request" for f in frames)


async def test_timed_out_write_is_reported_unapplied_not_claimed(client) -> None:
    """A gated write that times out reaches the model as not applied, is recorded
    as unapplied on the turn, and writes nothing (#0062).
    """
    from app.agent_tools import create_labels

    session_id = 902
    chat = await _ensure_chat_session(session_id)

    outbox = Outbox()
    broker = PendingApprovalBroker(timeout_seconds=0.05)
    audit = AuditWriter(session_factory=SessionFactory, session_id=session_id)
    deps = ChatDataRuntime(
        session_factory=SessionFactory,
        settings=settings,
        session_id=session_id,
        approvals=broker,
        outbox=outbox,
        audit=audit,
    )

    captured: dict = {}

    async def stream_function(messages, agent_info):
        # The write's tool return is what the model answers from.
        for msg in messages:
            for part in getattr(msg, "parts", []):
                if isinstance(part, ToolReturnPart):
                    captured["tool_return"] = part.model_response_str()
                    yield captured["tool_return"]
                    return
        yield {
            0: DeltaToolCall(
                name="create_labels",
                json_args=json.dumps({"names": ["Healthcare"]}),
                tool_call_id="1",
            )
        }

    def factory(tools_enabled=False):
        agent = Agent(FunctionModel(model_name="t", stream_function=stream_function))
        agent.tool(create_labels)
        return agent

    runtime = ChatRuntime(agent_factory=factory)

    frames: list[dict] = []

    async def consume() -> None:
        while True:
            frame = await outbox.get()
            if frame.get("type") == "_end":
                break
            frames.append(frame)

    consumer = asyncio.create_task(consume())
    events = [
        e async for e in run_agent_response(chat, [], "do it", runtime, deps=deps)
    ]
    await outbox.put(outbox.end_sentinel())
    await consumer

    # The write timed out (never approved).
    denied = [
        f
        for f in frames
        if f.get("type") == "tool_result" and f.get("approved") is False
    ]
    assert denied, "expected a timed-out write tool_result"
    assert denied[0]["decision"] == "timeout"

    # The model was told the write did not happen, and the turn records it.
    assert "timed out" in captured["tool_return"]
    assert "No write was performed" in captured["tool_return"]
    assert deps.unapplied_writes
    assert not any(o.get("executed") for o in deps.write_outcomes)
    done = events[-1]
    assert done["type"] == "done"
    assert "No write was performed" in done["content"]
    assert "Healthcare" not in [t["name"] for t in await _all_tags()]


# ---- tag tools -------------------------------------------------------------


async def _all_tags() -> list[dict]:

    async with SessionFactory() as session:
        result = await session.execute(select(Label).order_by(Label.name))
        return [
            {"id": t.id, "name": t.name, "color": t.color}
            for t in result.scalars().all()
        ]


async def _all_payees() -> list[dict]:
    async with SessionFactory() as session:
        result = await session.execute(select(Payee).order_by(Payee.name))
        return [{"id": p.id, "name": p.name} for p in result.scalars().all()]


async def test_write_create_payee_approved(client) -> None:
    from app.agent_tools import create_payee

    events, frames = await _drive(
        create_payee, "create_payee", {"name": "Lemonade Insurance"}, 1, "approved"
    )
    assert any(f["type"] == "approval_request" for f in frames)
    assert any(f["type"] == "tool_result" and f.get("approved") for f in frames)
    payees = await _all_payees()
    assert len(payees) == 1 and payees[0]["name"] == "Lemonade Insurance"
    # The new id comes back to the model, so the recurring write that needs a
    # ``payee_id`` can follow without another lookup (#0249).
    done = [e for e in events if e["type"] == "done"][0]
    assert f"id={payees[0]['id']}" in done["content"]
    rows = await _read_chat_tool_calls(1)
    assert rows[0].kind == "write" and rows[0].executed is True


async def test_write_create_payee_blank_name_refused(client) -> None:
    from app.agent_tools import create_payee

    events, frames = await _drive(
        create_payee, "create_payee", {"name": "  "}, 1, "approved"
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "payee name is required" in done["content"]
    assert not any(f["type"] == "approval_request" for f in frames)
    assert await _all_payees() == []


async def test_write_create_payee_denied_writes_nothing(client) -> None:
    from app.agent_tools import create_payee

    await _drive(create_payee, "create_payee", {"name": "Lemonade"}, 1, "denied")
    assert await _all_payees() == []


async def test_write_create_payee_find_or_create(client) -> None:
    from app.agent_tools import create_payee

    await _drive(create_payee, "create_payee", {"name": "Lemonade"}, 1, "approved")
    events, _frames = await _drive(
        create_payee, "create_payee", {"name": "lemonade"}, 1, "approved"
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "already exists" in done["content"]
    # Case-insensitive find-or-create leaves exactly one payee.
    assert len(await _all_payees()) == 1


# ---- batch tag tools (create_labels / add_tags_*) ------------------------------


async def _seed_ledger_entry_and_tags(client) -> tuple[int, int, int, int]:
    """Return (entry_id, tag A id, tag B id, tag C id) with entry pre-tagged A."""
    acc = await _create_account(client)
    async with SessionFactory() as session:
        tag_a = await repo.create_label(session, "A")
        tag_b = await repo.create_label(session, "B")
        tag_c = await repo.create_label(session, "C")
        entry = await repo.create_ledger_entry(
            session,
            account_id=acc["id"],
            entry_date=date(2026, 1, 1),
            amount=Decimal("10.00"),
            payee="P",
            memo=None,
            check_num=None,
        )
        await repo.set_entry_tags(session, entry.id, [tag_a.id])
        await session.commit()
        return entry.id, tag_a.id, tag_b.id, tag_c.id


# ---- agentic memory: remember / search_memories (AC.3–AC.7) -------------------


async def _drive_memory(
    tool_func,
    name,
    args,
    session_id,
    decision,
    *,
    session=None,
):
    """Drive a memory tool through ``run_agent_response``. ``decision`` is
    "approved" | "denied" | None (None => time out). Returns ``(events, frames)``.
    """
    outbox = Outbox()
    broker = PendingApprovalBroker(timeout_seconds=0.05 if decision is None else 60)
    audit = AuditWriter(session_factory=SessionFactory, session_id=session_id)
    deps = ChatDataRuntime(
        session_factory=SessionFactory,
        settings=settings,
        session_id=session_id,
        approvals=broker,
        outbox=outbox,
        audit=audit,
    )
    factory = _call_agent(tool_func, name, args)
    runtime = ChatRuntime(
        agent_factory=factory,
    )
    chat_session = await _ensure_chat_session(session_id, chat_session=session)

    frames: list[dict] = []

    async def consume():
        while True:
            frame = await outbox.get()
            if frame.get("type") == "_end":
                break
            if frame.get("type") == "approval_request" and decision is not None:
                broker.resolve(frame["grantId"], decision)
            frames.append(frame)

    consumer = asyncio.create_task(consume())
    events = [
        e
        async for e in run_agent_response(chat_session, [], "do it", runtime, deps=deps)
    ]
    await outbox.put(outbox.end_sentinel())
    await consumer
    return events, frames


async def test_remember_approve_persists_and_audits() -> None:
    """AC.3/AC.6 — on approval, `remember` persists a memory row and the audit
    trail records a write that executed."""
    events, frames = await _drive_memory(
        remember,
        "remember",
        {"content": "prefers tea", "kind": "preference", "importance": 2},
        1,
        "approved",
    )
    assert any(f["type"] == "approval_request" for f in frames)
    assert any(f.get("ok") is True for f in frames if f["type"] == "tool_result")

    async with SessionFactory() as session:
        rows = (await session.execute(select(Memory))).scalars().all()
        assert len(rows) == 1
        mem = rows[0]
        assert mem.content == "prefers tea"
        assert mem.kind == "preference"
        assert mem.importance == 2
        assert mem.origin_session_id == 1
        assert mem.archived is False

    calls = await _read_chat_tool_calls(1)
    assert calls[0].tool_name == "remember"
    assert calls[0].kind == "write"
    assert calls[0].executed is True
    assert calls[0].human_decision == "approval"


async def test_remember_denied_writes_nothing() -> None:
    """AC.3 — a denied `remember` persists no row."""
    events, frames = await _drive_memory(
        remember,
        "remember",
        {"content": "prefers tea", "kind": "preference"},
        1,
        "denied",
    )
    assert any(f["type"] == "approval_request" for f in frames)
    async with SessionFactory() as session:
        assert await repo.count_memories(session) == 0
    calls = await _read_chat_tool_calls(1)
    assert calls[0].executed is False
    assert calls[0].human_decision == "denied"


async def test_remember_timeout_writes_nothing() -> None:
    """AC.3 — a timed-out `remember` persists nothing."""
    events, frames = await _drive_memory(
        remember,
        "remember",
        {"content": "prefers tea"},
        1,
        None,
    )
    async with SessionFactory() as session:
        assert await repo.count_memories(session) == 0
    calls = await _read_chat_tool_calls(1)
    assert calls[0].executed is False
    assert calls[0].human_decision == "timeout"


async def test_remember_invalid_refused_before_approval() -> None:
    """AC.3 — invalid input (empty content / bad kind) is refused before any
    approval card, so no row."""
    for args in (
        {"content": ""},
        {"content": "x", "kind": "secret"},
        {"content": "x", "importance": 99},
    ):
        events, frames = await _drive_memory(
            remember,
            "remember",
            args,
            1,
            "approved",
        )
        assert not any(f["type"] == "approval_request" for f in frames)
        async with SessionFactory() as session:
            assert await repo.count_memories(session) == 0


async def test_search_memories_read_returns_matching_data() -> None:
    """AC.4/AC.6 — `search_memories` returns the memories matching the query,
    framed as data, audited as a read that didn't execute, with no approval."""
    async with SessionFactory() as session:
        await repo.create_memory(
            session, content="espresso preference", kind="preference"
        )
        await repo.create_memory(session, content="goal: save 10k", kind="goal")
        await session.commit()

    events, frames = await _drive_memory(
        search_memories,
        "search_memories",
        {"query": "espresso preferences", "top_k": 5},
        1,
        None,
    )
    assert not any(f["type"] == "approval_request" for f in frames)
    result = [f for f in frames if f["type"] == "tool_result"][-1]
    assert result["ok"] is True
    # The model-facing payload carries the delimited data block.
    text = "".join(str(e.get("content", "")) for e in events)
    assert MEMORY_SEARCH_HEADER in text
    assert "espresso preference" in text
    assert "save 10k" not in text

    calls = await _read_chat_tool_calls(1)
    assert calls[0].tool_name == "search_memories"
    assert calls[0].kind == "read"
    assert calls[0].executed is False


async def test_search_memories_top_k_bounded() -> None:
    """AC.4 — `search_memories` bounds top_k to ≤ 10."""
    async with SessionFactory() as session:
        for i in range(15):
            await repo.create_memory(session, content=f"budget note {i}")
        await session.commit()
    events, frames = await _drive_memory(
        search_memories,
        "search_memories",
        {"query": "budget", "top_k": 999},
        1,
        None,
    )
    result = [f for f in frames if f["type"] == "tool_result"][-1]
    assert result["ok"] is True
    text = "".join(str(e.get("content", "")) for e in events)
    assert "10. " in text
    assert "11. " not in text


async def test_search_memories_with_no_match_is_empty_not_an_error() -> None:
    async with SessionFactory() as session:
        await repo.create_memory(session, content="espresso preference")
        await session.commit()
    events, frames = await _drive_memory(
        search_memories,
        "search_memories",
        {"query": 'tennis NEAR("x" *', "top_k": 3},
        1,
        None,
    )
    result = [f for f in frames if f["type"] == "tool_result"][-1]
    assert result["ok"] is True
    text = "".join(str(e.get("content", "")) for e in events)
    assert MEMORY_SEARCH_HEADER not in text


async def test_memories_need_no_provider_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """#0327 — remembering and recalling make no provider call, so they work
    with no model configured (conftest's CODEX_HOME is empty)."""
    events, frames = await _drive_memory(
        remember, "remember", {"content": "prefers tea"}, 1, "approved"
    )
    assert any(f.get("ok") is True for f in frames if f["type"] == "tool_result")
    events, frames = await _drive_memory(
        search_memories, "search_memories", {"query": "tea"}, 1, None
    )
    assert "prefers tea" in "".join(str(e.get("content", "")) for e in events)


async def test_tool_update_ledger_entry_approval_shows_before_after(client) -> None:
    """#0067 — an entry update names the current value and the target value."""
    from app.agent_tools import update_ledger_entry

    acc = await _create_account(client)
    async with SessionFactory() as session:
        entry = await repo.create_ledger_entry(
            session,
            account_id=acc["id"],
            entry_date=date(2026, 1, 1),
            amount=Decimal("10.00"),
            payee="OldPlace",
            memo="old memo",
            check_num=None,
        )
        await session.commit()
        eid = entry.id

    events, frames = await _drive(
        update_ledger_entry,
        "update_ledger_entry",
        {
            "account_id": acc["id"],
            "entry_id": eid,
            "payee": "NewPlace",
            "memo": "new memo",
        },
        1,
        "approved",
    )
    approvals = [f for f in frames if f["type"] == "approval_request"]
    assert len(approvals) == 1
    desc = approvals[0]["description"]
    assert "Update entry #" in desc
    assert "payee 'OldPlace' → 'NewPlace'" in desc
    assert "memo 'old memo' → 'new memo'" in desc


async def test_tool_soft_delete_recurring_approval_names_series(client) -> None:
    """#0067 — deactivating a series names the series and its schedule."""
    from app.agent_tools import soft_delete_recurring

    acc = await _create_account(client)
    async with SessionFactory() as session:
        payee = await repo.create_payee(session, "RentCo")
        item = await repo.create_recurring(
            session,
            kind="bill",
            payee_id=payee.id,
            account_id=acc["id"],
            amount=Decimal("1500"),
            frequency="monthly",
            next_date=date(2026, 3, 1),
            remaining_count=None,
            memo=None,
        )
        await session.commit()
        iid = item.id

    events, frames = await _drive(
        soft_delete_recurring,
        "soft_delete_recurring",
        {"item_id": iid},
        1,
        "approved",
    )
    approvals = [f for f in frames if f["type"] == "approval_request"]
    assert len(approvals) == 1
    desc = approvals[0]["description"]
    assert "Deactivate bill series #" in desc
    assert "'RentCo'" in desc
    # Money crosses every boundary through money_str, so two places (#0302).
    assert "1500.00 monthly" in desc


class _FakeComputeClient:
    """Records sandbox calls for durable-session integration coverage."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, int]] = []

    async def run(self, session_id: str, command: str, timeout: int) -> ComputeResult:
        self.calls.append((session_id, command, timeout))
        return ComputeResult(
            status="completed",
            exit_code=0,
            stdout="a\nb\n",
            stderr="",
            truncated=False,
            job_id="j1",
        )


async def test_sandbox_tool_passes_unique_session_id() -> None:
    """AC.7 integration — a sandbox tool driven through ``run_agent_response``
    passes the session's globally-unique compute session id to the client."""
    session_id = 991
    cs = ChatSession(
        id=session_id,
        title="t",
        uid=uuid.uuid4(),
        search_enabled=False,
        tools_enabled=True,
    )
    chat_session = await _ensure_chat_session(session_id, chat_session=cs)
    assert chat_session.uid is not None
    expected = compute_session_id(chat_session.uid)
    outbox = Outbox()
    broker = PendingApprovalBroker(timeout_seconds=60)
    audit = AuditWriter(session_factory=SessionFactory, session_id=session_id)
    fake = _FakeComputeClient()
    deps = ChatDataRuntime(
        session_factory=SessionFactory,
        settings=settings,
        session_id=session_id,
        pyvisor_session_id=expected,
        approvals=broker,
        outbox=outbox,
        audit=audit,
        compute_enabled=True,
        compute_client=fake,
    )
    factory = _call_agent(list_dir, "list_dir", {"path": "."})
    runtime = ChatRuntime(
        agent_factory=factory,
    )
    events = [
        e
        async for e in run_agent_response(chat_session, [], "do it", runtime, deps=deps)
    ]
    assert fake.calls, "expected the sandbox tool to call the compute client"
    for sid, _command, _timeout in fake.calls:
        assert sid == expected
    # Still audited as an autonomous read, never executed/approved.
    calls = await _read_chat_tool_calls(session_id)
    assert any(c.tool_name == "list_dir" and c.kind == "read" for c in calls)
    assert any(e["type"] == "done" for e in events)


async def test_run_bash_audit_round_trips_exact_unicode_args_server_side_only() -> None:
    command = "python -c 'print(\"café € synthetic\")'"
    events, frames = await _drive(
        run_bash_cmd,
        "run_bash_cmd",
        {"command": command, "timeout_seconds": 45},
        992,
        None,
        compute_client=_FakeComputeClient(),
        exact_audit=True,
    )
    calls = await _read_chat_tool_calls(992)
    assert calls[0].args == {"command": command, "timeout_seconds": 45}
    assert calls[0].terminal_status == "succeeded"
    assert calls[0].error_code is None
    # Exact arguments are audit-only: neither activity frames nor assistant
    # output replay the command body.
    assert command not in json.dumps(frames, ensure_ascii=False)
    assert command not in json.dumps(events, ensure_ascii=False)


async def test_run_bash_invalid_call_is_audited_before_validation() -> None:
    events, _frames = await _drive(
        run_bash_cmd,
        "run_bash_cmd",
        {"command": "", "timeout_seconds": None},
        993,
        None,
        compute_client=_FakeComputeClient(),
        exact_audit=True,
    )
    calls = await _read_chat_tool_calls(993)
    assert calls[0].args == {"command": "", "timeout_seconds": None}
    assert calls[0].terminal_status == "invalid"
    assert calls[0].error_code == "validation"
    assert any(event["type"] == "done" for event in events)


async def test_created_chat_sessions_have_unique_uid() -> None:
    """AC.7 — a freshly created ChatSession gets a non-null, globally-unique
    ``uid`` (the repo's python-side default), the source of its Pyvisor id."""
    uids: list[str] = []
    for _ in range(2):
        async with SessionFactory() as session:
            cs = await repo.create_chat_session(
                session, title="t", search_enabled=False, tools_enabled=True
            )
            await session.commit()
            await session.refresh(cs)
            assert cs.uid is not None
            uids.append(str(cs.uid))
    assert len(uids) == 2
    assert len(set(uids)) == 2  # globally unique


# ---- set_occurrence_amounts (#0322) -----------------------------------


async def test_tool_list_recurring_reports_the_effective_next_amount(client) -> None:
    acc = await _create_account(client)
    item_id = await _create_recurring(acc["id"], await _create_payee())
    async with SessionFactory() as session:
        await repo.set_override(session, item_id, date(2026, 3, 1), Decimal("65.00"))
        await session.commit()
    from app.agent_tools import list_recurring

    compute = _InputComputeClient()
    await _drive(list_recurring, "list_recurring", {}, 1, None, compute_client=compute)
    rows = [json.loads(line) for line in compute.uploads[-1][1].decode().splitlines()]
    assert rows[0]["amount"] == "40.00"
    assert rows[0]["scheduled_amount"] == "65.00"
    assert rows[0]["next_amount_overridden"] is True


async def test_tool_set_occurrence_amounts_approved(client) -> None:
    acc = await _create_account(client)
    item_id = await _create_recurring(acc["id"], await _create_payee("PowerCo"))
    async with SessionFactory() as session:
        await repo.set_override(session, item_id, date(2026, 5, 1), Decimal("70.00"))
        await session.commit()
    from app.agent_tools import set_occurrence_amounts

    args = {
        "item_id": item_id,
        "overrides": [
            {"due_date": "2026-04-01", "amount": "55.5"},
            {"due_date": "2026-05-01", "amount": None},
        ],
    }
    _events, frames = await _drive(
        set_occurrence_amounts, "set_occurrence_amounts", args, 1, "approved"
    )
    [request] = [f for f in frames if f["type"] == "approval_request"]
    assert "'PowerCo'" in request["description"]
    assert request["changes"]["columns"] == ["Date", "Before", "After"]
    assert request["changes"]["rows"] == [
        ["2026-04-01", "$40.00", "$55.50"],
        ["2026-05-01", "$70.00", "$40.00 (series)"],
    ]
    assert any(f["type"] == "tool_result" and f.get("approved") for f in frames)
    async with SessionFactory() as session:
        overrides = await repo.override_amounts(session, [item_id])
    assert overrides == {item_id: {date(2026, 4, 1): Decimal("55.50")}}


async def test_tool_set_occurrence_amounts_denied_writes_nothing(client) -> None:
    acc = await _create_account(client)
    item_id = await _create_recurring(acc["id"], await _create_payee())
    from app.agent_tools import set_occurrence_amounts

    args = {
        "item_id": item_id,
        "overrides": [{"due_date": "2026-04-01", "amount": "55.00"}],
    }
    await _drive(set_occurrence_amounts, "set_occurrence_amounts", args, 1, "denied")
    async with SessionFactory() as session:
        assert await repo.override_amounts(session, [item_id]) == {}


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        ({"due_date": "2026-04-02", "amount": "55.00"}, "not one of"),
        ({"due_date": "2026-04-01", "amount": "0"}, "positive"),
        ({"due_date": "2026-04-01", "amount": "1.234"}, "two decimal places"),
    ],
)
async def test_tool_set_occurrence_amounts_refused_before_approval(
    client, override: dict, reason: str
) -> None:
    acc = await _create_account(client)
    item_id = await _create_recurring(acc["id"], await _create_payee())
    from app.agent_tools import set_occurrence_amounts

    events, frames = await _drive(
        set_occurrence_amounts,
        "set_occurrence_amounts",
        {"item_id": item_id, "overrides": [override]},
        1,
        "approved",
    )
    assert not any(f["type"] == "approval_request" for f in frames)
    results = [f for f in frames if f["type"] == "tool_result"]
    assert results and results[-1]["ok"] is False
    assert reason in results[-1]["error"]
    async with SessionFactory() as session:
        assert await repo.override_amounts(session, [item_id]) == {}


async def test_tool_set_occurrence_amounts_unknown_series_refused(client) -> None:
    from app.agent_tools import set_occurrence_amounts

    _events, frames = await _drive(
        set_occurrence_amounts,
        "set_occurrence_amounts",
        {"item_id": 99999, "overrides": [{"due_date": "2026-04-01", "amount": "1"}]},
        1,
        "approved",
    )
    assert not any(f["type"] == "approval_request" for f in frames)


async def test_general_batch_approval_selects_atomic_replacements_and_verifies(
    client,
) -> None:
    from app.agent_tools import set_labels_batch

    entry_id, old_label, new_label, _ = await _seed_ledger_entry_and_labels(client)
    async with SessionFactory() as session:
        first = await repo.get_ledger_entry(session, entry_id)
        other = await repo.create_ledger_entry(
            session,
            account_id=first.account_id,
            entry_date=date(2026, 1, 2),
            amount=Decimal("-20.00"),
            payee="Other",
            memo=None,
            check_num=None,
        )
        await repo.set_entry_label(session, other.id, old_label)
        await session.commit()
        other_id = other.id
    assignments = [{"label_id": new_label, "entry_ids": [entry_id, other_id]}]
    events, frames = await _drive(
        set_labels_batch,
        "set_labels_batch",
        {"assignments": assignments},
        1,
        "approved",
        selected_rows=[0],
    )
    approvals = [frame for frame in frames if frame["type"] == "approval_request"]
    assert len(approvals) == 1
    assert len(approvals[0]["changes"]["selectionIds"]) == 2
    assert approvals[0]["changes"]["rows"][1] == [
        "-$20.00",
        f"entry #{other_id} 'Other'",
        "A",
        "B",
    ]
    # Only the selected row executes; the deselected entry keeps its label.
    assert await _entry_label(entry_id) == new_label
    assert await _entry_label(other_id) == old_label
    result = _done_json(events)
    assert result["changed_identifiers"] == [f"ledger:{entry_id}:label:{new_label}"]
    assert result["changed_count"] == 1
    assert result["verified_count"] == 1
    assert result["failed_count"] == 0
    calls = await _read_chat_tool_calls(1)
    assert calls[-1].approval_selection["selected"] == [
        {"label_id": new_label, "item_ids": [], "entry_ids": [entry_id]}
    ]
    assert calls[-1].approval_selection["deselected"] == [
        {"label_id": new_label, "item_ids": [], "entry_ids": [other_id]}
    ]


@pytest.mark.parametrize("invalid", ["label", "entry", "empty"])
async def test_invalid_reviewed_batch_returns_actionable_recovery_before_approval(
    client, invalid
):
    from app.agent_tools import set_labels_batch

    entry_id, old_label, new_label, _ = await _seed_ledger_entry_and_labels(client)
    assignment = {
        "label_id": 0 if invalid == "label" else new_label,
        "entry_ids": []
        if invalid == "empty"
        else [0 if invalid == "entry" else entry_id],
    }
    events, frames = await _drive(
        set_labels_batch,
        "set_labels_batch",
        {"assignments": [assignment]},
        1,
        "approved",
    )
    assert not any(frame["type"] == "approval_request" for frame in frames)
    answer = next(event["content"] for event in events if event["type"] == "done")
    assert "No write was performed" in answer
    assert "list_labels" in answer
    assert "retry the corrected complete batch in this turn" in answer
    assert await _entry_label(entry_id) == old_label


@pytest.mark.parametrize("target", ["ledger", "series"])
async def test_label_scope_agent_assign_clear_and_denial(client, target) -> None:
    from app.agent_tools import update_ledger_entry, update_recurring

    account = await _create_account(client)
    category = (
        await client.post("/api/labels", json={"name": "Budget category"})
    ).json()["id"]
    if target == "ledger":
        row = (
            await client.post(
                f"/api/accounts/{account['id']}/ledger",
                json={
                    "date": "2026-10-01",
                    "amount": "10.00",
                    "kind": "withdrawal",
                    "payee": "Synthetic",
                },
            )
        ).json()
        tool, name = update_ledger_entry, "update_ledger_entry"
        args = {"account_id": account["id"], "entry_id": row["id"]}
    else:
        payee = (await client.post("/api/payees", json={"name": "Synthetic"})).json()[
            "id"
        ]
        row = (
            await client.post(
                "/api/recurring",
                json={
                    "kind": "bill",
                    "payee_id": payee,
                    "account_id": account["id"],
                    "amount": "10.00",
                    "frequency": "monthly",
                    "next_date": "2026-10-20",
                },
            )
        ).json()
        tool, name = update_recurring, "update_recurring"
        args = {"item_id": row["id"]}
    for session_id, edits, decision, expected in [
        (801, {"label_id": category}, "denied", None),
        (802, {"label_id": category}, "approved", category),
        (803, {"clear_label": True}, "approved", None),
    ]:
        _events, frames = await _drive(
            tool, name, {**args, **edits}, session_id, decision
        )
        assert any(frame["type"] == "approval_request" for frame in frames)
        async with SessionFactory() as db:
            item = await (
                repo.get_ledger_entry(db, row["id"])
                if target == "ledger"
                else repo.get_recurring(db, row["id"])
            )
            assert item.label_id == expected


@pytest.mark.parametrize(
    "args", [{"start": "2026-01-01", "end": "2026-01-31"}, {}, {"end": "2026-01-31"}]
)
async def test_read_budget_returns_the_api_response_without_approval_or_sandbox(
    client,
    args,
) -> None:
    from app.agent_tools import read_budget

    expected = await client.get("/api/budget", params=args)
    assert expected.status_code == 200
    events, frames = await _drive(read_budget, "read_budget", args, 804, None)
    done = next(event for event in events if event["type"] == "done")
    assert json.loads(done["content"]) == expected.json()
    assert not any(frame["type"] == "approval_request" for frame in frames)
    assert any(
        frame.get("tool") == "read_budget"
        and frame["type"] == "tool_result"
        and frame["ok"]
        for frame in frames
    )


async def test_tool_create_recurring_with_a_label(client) -> None:
    acc = await _create_account(client)
    payee_id = await _create_payee()
    label_id = await _create_label("Utilities")
    from app.agent_tools import create_recurring
    from app.models import RecurringItem

    args = {
        "kind": "bill",
        "payee_id": payee_id,
        "account_id": acc["id"],
        "amount": "55.00",
        "frequency": "monthly",
        "next_date": "2026-04-01",
        "label_id": label_id,
    }
    await _drive(create_recurring, "create_recurring", args, 1, "approved")
    async with SessionFactory() as session:
        items = list((await session.execute(select(RecurringItem))).scalars())
    assert [item.label_id for item in items] == [label_id]


async def test_tool_update_recurring_sets_keeps_and_clears_the_label(client) -> None:
    acc = await _create_account(client)
    payee_id = await _create_payee()
    item_id = await _create_recurring(acc["id"], payee_id)
    label_id = await _create_label("Streaming")
    from app.agent_tools import update_recurring

    _events, frames = await _drive(
        update_recurring,
        "update_recurring",
        {"item_id": item_id, "label_id": label_id},
        1,
        "approved",
    )
    desc = [f for f in frames if f["type"] == "approval_request"][0]["description"]
    assert "Unlabelled" in desc and "Streaming" in desc
    assert await _item_label(item_id) == label_id

    # An edit that names no label leaves the series label alone.
    await _drive(
        update_recurring,
        "update_recurring",
        {"item_id": item_id, "amount": "41.00"},
        1,
        "approved",
    )
    assert await _item_label(item_id) == label_id

    _events, frames = await _drive(
        update_recurring,
        "update_recurring",
        {"item_id": item_id, "clear_label": True},
        1,
        "approved",
    )
    desc = [f for f in frames if f["type"] == "approval_request"][0]["description"]
    assert "Streaming" in desc and "Unlabelled" in desc
    assert await _item_label(item_id) is None
    calls = await _read_chat_tool_calls(1)
    assert calls[-1].args == {"item_id": item_id, "clear_label": True}


async def test_tool_enter_recurring_defaults_to_the_series_label(client) -> None:
    acc = await _create_account(client)
    payee_id = await _create_payee("Netflix")
    item_id = await _create_recurring(acc["id"], payee_id)
    series_label = await _create_label("Streaming")
    other_label = await _create_label("Fun")
    async with SessionFactory() as session:
        await repo.set_item_label(session, item_id, series_label)
        await session.commit()
    from app.agent_tools import enter_recurring

    base = {
        "item_id": item_id,
        "account_id": acc["id"],
        "amount": "40.00",
        "payee_id": payee_id,
    }
    for entry_date, extra in (
        ("2026-03-01", {}),
        ("2026-04-01", {"label_id": other_label}),
        ("2026-05-01", {"clear_label": True}),
    ):
        await _drive(
            enter_recurring,
            "enter_recurring",
            {**base, "date": entry_date, **extra},
            1,
            "approved",
        )
    by_date = {
        entry.date.isoformat(): entry.label_id
        for entry in await _ledger_entries(acc["id"])
    }
    assert by_date == {
        "2026-03-01": series_label,
        "2026-04-01": other_label,
        "2026-05-01": None,
    }
    # Entering never changes the series' own label.
    assert await _item_label(item_id) == series_label


async def test_tool_list_labels(client) -> None:
    await client.post("/api/labels", json={"name": "Groceries"})
    await client.post("/api/labels", json={"name": "Work"})
    from app.agent_tools import list_labels

    events, frames = await _drive(list_labels, "list_labels", {}, 1, None)
    done = [e for e in events if e["type"] == "done"]
    assert done
    payload = json.loads(done[0]["content"])
    assert [t["name"] for t in payload] == ["Groceries", "Work"]
    assert all(t["usage"] == 0 for t in payload)
    assert not any(f["type"] == "approval_request" for f in frames)
    rows = await _read_chat_tool_calls(1)
    assert rows and rows[0].kind == "read" and rows[0].executed is False


async def test_write_create_label_approved(client) -> None:
    from app.agent_tools import create_label

    events, frames = await _drive(
        create_label, "create_label", {"name": "Groceries"}, 1, "approved"
    )
    assert any(f["type"] == "approval_request" for f in frames)
    assert any(f["type"] == "tool_result" and f.get("approved") for f in frames)
    labels = await _all_labels()
    assert len(labels) == 1 and labels[0]["name"] == "Groceries"
    rows = await _read_chat_tool_calls(1)
    assert rows[0].kind == "write" and rows[0].executed is True


async def test_write_create_label_blank_name_refused(client) -> None:
    from app.agent_tools import create_label

    events, frames = await _drive(
        create_label, "create_label", {"name": "  "}, 1, "approved"
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "label name is required" in done["content"]
    assert not any(f["type"] == "approval_request" for f in frames)
    assert await _all_labels() == []


async def test_write_create_label_find_or_create(client) -> None:
    from app.agent_tools import create_label

    await _drive(create_label, "create_label", {"name": "Groceries"}, 1, "approved")
    events, _frames = await _drive(
        create_label, "create_label", {"name": "groceries"}, 1, "approved"
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "already exists" in done["content"]
    # Case-insensitive find-or-create leaves exactly one label.
    assert len(await _all_labels()) == 1


async def test_write_delete_label_approved(client) -> None:
    from app.agent_tools import create_label, delete_label

    await _drive(create_label, "create_label", {"name": "Temp"}, 1, "approved")
    labels = await _all_labels()
    assert len(labels) == 1
    events, frames = await _drive(
        delete_label, "delete_label", {"label_id": labels[0]["id"]}, 1, "approved"
    )
    assert any(f["type"] == "tool_result" and f.get("approved") for f in frames)
    assert await _all_labels() == []


async def test_write_delete_label_in_use_refused_before_approval(client) -> None:
    # Attach the label to a recurring series so its usage is > 0.
    resp = await client.post("/api/labels", json={"name": "Used"})
    label_id = resp.json()["id"]
    acc = await _create_account(client)
    payee_id = await _create_payee()
    from datetime import date as _date

    async with SessionFactory() as session:
        await services.create_recurring(
            session,
            kind="bill",
            payee_id=payee_id,
            account_id=acc["id"],
            amount="40.00",
            frequency="monthly",
            next_date=_date(2026, 3, 1),
            remaining_count=None,
            memo=None,
            label_id=label_id,
        )
        await session.commit()

    from app.agent_tools import delete_label

    events, frames = await _drive(
        delete_label, "delete_label", {"label_id": label_id}, 1, "approved"
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "cannot be deleted" in done["content"]
    assert not any(f["type"] == "approval_request" for f in frames)
    # The label is still present.
    assert len(await _all_labels()) == 1


async def test_write_delete_label_not_found_refused(client) -> None:
    from app.agent_tools import delete_label

    events, frames = await _drive(
        delete_label, "delete_label", {"label_id": 9999}, 1, "approved"
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "not found" in done["content"]
    assert not any(f["type"] == "approval_request" for f in frames)


async def test_tool_create_labels_approved_commits(client) -> None:
    from app.agent_tools import create_labels

    events, frames = await _drive(
        create_labels,
        "create_labels",
        {"names": ["Groceries", "Utilities"]},
        1,
        "approved",
    )
    # One approval for the whole batch, not one per label.
    approval_reqs = [f for f in frames if f["type"] == "approval_request"]
    assert len(approval_reqs) == 1
    results = [f for f in frames if f["type"] == "tool_result" and f["kind"] == "write"]
    assert results and results[0]["ok"] is True
    assert results[0]["grantId"] == approval_reqs[0]["grantId"]
    labels = await _all_labels()
    assert {t["name"] for t in labels} == {"Groceries", "Utilities"}
    done = [e for e in events if e["type"] == "done"][0]
    assert "created" in done["content"]
    rows = await _read_chat_tool_calls(1)
    assert len(rows) == 1 and rows[0].kind == "write" and rows[0].executed is True


async def test_tool_create_labels_find_or_create_no_duplicate(client) -> None:
    async with SessionFactory() as session:
        await repo.create_label(session, "Groceries")
        await session.commit()
    from app.agent_tools import create_labels

    events, frames = await _drive(
        create_labels,
        "create_labels",
        {"names": ["Groceries", "Rent"]},
        1,
        "approved",
    )
    labels = await _all_labels()
    assert {t["name"] for t in labels} == {"Groceries", "Rent"}
    done = [e for e in events if e["type"] == "done"][0]
    assert "already exists" in done["content"] and "created" in done["content"]


async def test_set_labels_batch_replaces_an_entry_label(client) -> None:
    from app.agent_tools import set_labels_batch

    eid, aid, bid, _ = await _seed_ledger_entry_and_labels(client)
    events, frames = await _drive(
        set_labels_batch,
        "set_labels_batch",
        {"assignments": [{"label_id": bid, "entry_ids": [eid]}]},
        1,
        "approved",
    )
    approvals = [f for f in frames if f["type"] == "approval_request"]
    assert len(approvals) == 1
    assert approvals[0]["changes"]["rows"] == [
        ["$10.00", f"entry #{eid} 'P'", "A", "B"]
    ]
    assert (
        approvals[0]["description"] == f"Batch label change — entry #{eid} 'P': A → B"
    )
    # The old label is replaced, not kept alongside the new one.
    assert await _entry_label(eid) == bid
    result = _done_json(events)
    assert result["changed_identifiers"] == [f"ledger:{eid}:label:{bid}"]
    assert result["unchanged_identifiers"] == []
    assert result["verification_failed_identifiers"] == []
    assert (result["changed_count"], result["verified_count"]) == (1, 1)


async def test_set_labels_batch_denied_leaves_the_entry_label(client) -> None:
    from app.agent_tools import set_labels_batch

    eid, aid, bid, _ = await _seed_ledger_entry_and_labels(client)
    events, _frames = await _drive(
        set_labels_batch,
        "set_labels_batch",
        {"assignments": [{"label_id": bid, "entry_ids": [eid]}]},
        1,
        "denied",
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "denied" in done["content"]
    assert await _entry_label(eid) == aid


async def test_set_labels_batch_null_clears_series_and_entry_labels(client) -> None:
    from app.agent_tools import set_labels_batch

    eid, aid, _, _ = await _seed_ledger_entry_and_labels(client)
    iid = await _seed_series(await _entry_account(eid), "Gym", "30", label_id=aid)
    events, frames = await _drive(
        set_labels_batch,
        "set_labels_batch",
        {"assignments": [{"label_id": None, "item_ids": [iid], "entry_ids": [eid]}]},
        1,
        "approved",
    )
    approvals = [f for f in frames if f["type"] == "approval_request"]
    assert len(approvals) == 1
    assert approvals[0]["changes"]["rows"] == [
        ["-$30.00", f"series #{iid} 'Gym'", "A", "[none]"],
        ["$10.00", f"entry #{eid} 'P'", "A", "[none]"],
    ]
    assert approvals[0]["description"] == (
        f"Batch label change — series #{iid} 'Gym': A → [none]; "
        f"entry #{eid} 'P': A → [none]"
    )
    assert await _item_label(iid) is None
    assert await _entry_label(eid) is None
    result = _done_json(events)
    assert result["changed_identifiers"] == [
        f"recurring:{iid}:label:none",
        f"ledger:{eid}:label:none",
    ]
    assert (result["verified_count"], result["failed_count"]) == (2, 0)


async def test_set_labels_batch_reports_an_already_set_label_unchanged(client) -> None:
    from app.agent_tools import set_labels_batch

    eid, aid, _, _ = await _seed_ledger_entry_and_labels(client)
    events, frames = await _drive(
        set_labels_batch,
        "set_labels_batch",
        {"assignments": [{"label_id": aid, "entry_ids": [eid]}]},
        1,
        "approved",
    )
    result = _done_json(events)
    assert result["changed_count"] == 0
    assert result["unchanged_identifiers"] == [f"ledger:{eid}:label:{aid}"]
    assert result["verified_count"] == 1
    assert await _entry_label(eid) == aid


async def test_set_labels_batch_repeated_target_is_blocked_before_approval(
    client,
) -> None:
    from app.agent_tools import set_labels_batch

    eid, aid, bid, _ = await _seed_ledger_entry_and_labels(client)
    events, frames = await _drive(
        set_labels_batch,
        "set_labels_batch",
        {
            "assignments": [
                {"label_id": bid, "entry_ids": [eid]},
                {"label_id": None, "entry_ids": [eid]},
            ]
        },
        1,
        "approved",
    )
    assert not any(f["type"] == "approval_request" for f in frames)
    results = [f for f in frames if f["type"] == "tool_result"]
    assert results and results[-1]["ok"] is False
    assert "only one label assignment" in results[-1]["error"]
    calls = await _read_chat_tool_calls(1)
    assert calls[-1].terminal_status == "blocked"
    assert calls[-1].executed is False
    assert await _entry_label(eid) == aid


async def test_tool_set_labels_batch_one_approval_many_assignments(client) -> None:
    """AC (#0063) — a single set_labels_batch approved write surfaces ONE
    approval card covering several distinct label→targets assignments."""
    from app.agent_tools import set_labels_batch

    acc = await _create_account(client)
    async with SessionFactory() as session:
        label_x = await repo.create_label(session, "X")
        label_y = await repo.create_label(session, "Y")
        payee = await repo.create_payee(session, "BatchCo")
        item1 = await repo.create_recurring(
            session,
            kind="bill",
            payee_id=payee.id,
            account_id=acc["id"],
            amount=Decimal("10"),
            frequency="monthly",
            next_date=date(2026, 1, 1),
            remaining_count=None,
            memo=None,
        )
        item2 = await repo.create_recurring(
            session,
            kind="bill",
            payee_id=payee.id,
            account_id=acc["id"],
            amount=Decimal("20"),
            frequency="monthly",
            next_date=date(2026, 2, 1),
            remaining_count=None,
            memo=None,
        )
        entry1 = await repo.create_ledger_entry(
            session,
            account_id=acc["id"],
            entry_date=date(2026, 1, 1),
            amount=Decimal("5.00"),
            payee="P1",
            memo=None,
            check_num=None,
        )
        entry2 = await repo.create_ledger_entry(
            session,
            account_id=acc["id"],
            entry_date=date(2026, 1, 2),
            amount=Decimal("6.00"),
            payee="P2",
            memo=None,
            check_num=None,
        )
        await session.commit()
        (
            xid,
            yid,
            iid1,
            iid2,
            eid1,
            eid2,
        ) = (label_x.id, label_y.id, item1.id, item2.id, entry1.id, entry2.id)

    assignments = [
        {"label_id": xid, "item_ids": [iid1]},
        {"label_id": yid, "item_ids": [iid2]},
        {"label_id": xid, "entry_ids": [eid1]},
        {"label_id": yid, "entry_ids": [eid2]},
    ]
    events, frames = await _drive(
        set_labels_batch,
        "set_labels_batch",
        {"assignments": assignments},
        1,
        "approved",
    )
    # Exactly one approval card for the whole batch.
    approvals = [f for f in frames if f["type"] == "approval_request"]
    assert len(approvals) == 1
    assert approvals[0]["changes"]["columns"] == [
        "Amount",
        "Target",
        "Before",
        "After",
    ]
    assert approvals[0]["changes"]["rows"] == [
        ["-$10.00", f"series #{iid1} 'BatchCo'", "[none]", "X"],
        ["-$20.00", f"series #{iid2} 'BatchCo'", "[none]", "Y"],
        ["$5.00", f"entry #{eid1} 'P1'", "[none]", "X"],
        ["$6.00", f"entry #{eid2} 'P2'", "[none]", "Y"],
    ]
    assert len(approvals[0]["changes"]["selectionIds"]) == 4
    desc = approvals[0]["description"]
    # The card enumerates each concrete before→after delta (not a bare one-liner).
    assert desc.startswith("Batch label change")
    assert f"series #{iid1} 'BatchCo': [none] → X" in desc
    assert f"series #{iid2} 'BatchCo': [none] → Y" in desc
    assert f"entry #{eid1} 'P1': [none] → X" in desc
    assert f"entry #{eid2} 'P2': [none] → Y" in desc
    assert (await _item_label(iid1), await _item_label(iid2)) == (xid, yid)
    assert (await _entry_label(eid1), await _entry_label(eid2)) == (xid, yid)


async def test_tool_set_labels_batch_series_approval_shows_before_after(
    client,
) -> None:
    """#0067 — a label change names the series and its current → resulting label."""
    from app.agent_tools import set_labels_batch

    acc = await _create_account(client)
    async with SessionFactory() as session:
        upkeep = await repo.create_label(session, "Upkeep")
        housing = await repo.create_label(session, "Housing")
        await session.commit()
        uid, hid = upkeep.id, housing.id
    iid = await _seed_series(acc["id"], "ACME", "25", label_id=hid)

    events, frames = await _drive(
        set_labels_batch,
        "set_labels_batch",
        {"assignments": [{"label_id": uid, "item_ids": [iid]}]},
        1,
        "approved",
    )
    approvals = [f for f in frames if f["type"] == "approval_request"]
    assert len(approvals) == 1
    assert f"series #{iid} 'ACME': Housing → Upkeep" in approvals[0]["description"]
    assert approvals[0]["changes"]["rows"] == [
        ["-$25.00", f"series #{iid} 'ACME'", "Housing", "Upkeep"]
    ]
    assert await _item_label(iid) == uid


async def test_tool_set_labels_batch_denied_no_write(client) -> None:
    """A denied set_labels_batch persists nothing (no partial application)."""
    from app.agent_tools import set_labels_batch

    acc = await _create_account(client)
    async with SessionFactory() as session:
        label_a = await repo.create_label(session, "A")
        payee = await repo.create_payee(session, "BnCo")
        item = await repo.create_recurring(
            session,
            kind="bill",
            payee_id=payee.id,
            account_id=acc["id"],
            amount=Decimal("10"),
            frequency="monthly",
            next_date=date(2026, 1, 1),
            remaining_count=None,
            memo=None,
        )
        await session.commit()
        aid, iid = label_a.id, item.id

    events, frames = await _drive(
        set_labels_batch,
        "set_labels_batch",
        {"assignments": [{"label_id": aid, "item_ids": [iid]}]},
        1,
        "denied",
    )
    done = [e for e in events if e["type"] == "done"][0]
    assert "denied" in done["content"]
    assert await _item_label(iid) is None


async def test_invalid_label_is_resolved_and_retried_in_same_turn(client, monkeypatch):
    from app.agent_tools import list_labels, set_labels_batch

    entry_id, old_label, new_label, _ = await _seed_ledger_entry_and_labels(client)
    async with SessionFactory() as session:
        intended_name = (await repo.get_label(session, new_label)).name

    async def stream_function(messages, agent_info):
        returns = [
            part
            for msg in messages
            for part in msg.parts
            if isinstance(part, ToolReturnPart)
        ]
        if not returns:
            name, args = (
                "set_labels_batch",
                {"assignments": [{"label_id": 0, "entry_ids": [entry_id]}]},
            )
        elif len(returns) == 1:
            assert (
                "retry the corrected complete batch" in returns[-1].model_response_str()
            )
            name, args = "list_labels", {}
        elif len(returns) == 2:
            labels = json.loads(returns[-1].model_response_str())
            resolved_id = next(
                label["id"] for label in labels if label["name"] == intended_name
            )
            name, args = (
                "set_labels_batch",
                {"assignments": [{"label_id": resolved_id, "entry_ids": [entry_id]}]},
            )
        else:
            yield returns[-1].model_response_str()
            return
        yield {
            0: DeltaToolCall(
                name=name, json_args=json.dumps(args), tool_call_id=str(len(returns))
            )
        }

    def factory(*_args, **_kwargs):
        def build(tools_enabled=False):
            agent = Agent(
                FunctionModel(model_name="t", stream_function=stream_function)
            )
            agent.tool(set_labels_batch)
            agent.tool(list_labels)
            return agent

        return build

    monkeypatch.setattr(f"{__name__}._call_agent", factory)
    events, frames = await _drive(
        set_labels_batch, "set_labels_batch", {}, 1, "approved"
    )
    assert len([frame for frame in frames if frame["type"] == "approval_request"]) == 1
    assert _done_json(events)["verified_count"] == 1
    # The one label is replaced: the entry ends with the resolved label only.
    assert await _entry_label(entry_id) == new_label


async def _all_labels() -> list[dict]:

    async with SessionFactory() as session:
        result = await session.execute(select(Label).order_by(Label.name))
        return [
            {"id": t.id, "name": t.name, "color": t.color}
            for t in result.scalars().all()
        ]


async def _create_label(name: str) -> int:
    async with SessionFactory() as session:
        label = await repo.create_label(session, name)
        await session.commit()
        return label.id


def _done_json(events) -> dict:
    return json.loads(next(e["content"] for e in events if e["type"] == "done"))


async def _entry_account(entry_id: int) -> int:
    async with SessionFactory() as session:
        entry = await repo.get_ledger_entry(session, entry_id)
        assert entry is not None
        return entry.account_id


async def _entry_label(entry_id: int) -> int | None:
    async with SessionFactory() as session:
        entry = await repo.get_ledger_entry(session, entry_id)
        assert entry is not None
        return entry.label_id


async def _item_label(item_id: int) -> int | None:
    async with SessionFactory() as session:
        item = await repo.get_recurring(session, item_id)
        assert item is not None
        return item.label_id


async def _seed_ledger_entry_and_labels(client) -> tuple[int, int, int, int]:
    """Return (entry_id, label A id, label B id, label C id) with the entry labelled A."""
    acc = await _create_account(client)
    async with SessionFactory() as session:
        label_a = await repo.create_label(session, "A")
        label_b = await repo.create_label(session, "B")
        label_c = await repo.create_label(session, "C")
        entry = await repo.create_ledger_entry(
            session,
            account_id=acc["id"],
            entry_date=date(2026, 1, 1),
            amount=Decimal("10.00"),
            payee="P",
            memo=None,
            check_num=None,
        )
        await repo.set_entry_label(session, entry.id, label_a.id)
        await session.commit()
        return entry.id, label_a.id, label_b.id, label_c.id


async def _seed_series(
    account_id: int, payee: str, amount: str, label_id: int | None = None
) -> int:
    """A monthly bill series, optionally labelled."""
    async with SessionFactory() as session:
        payee_row = await repo.create_payee(session, payee)
        item = await repo.create_recurring(
            session,
            kind="bill",
            payee_id=payee_row.id,
            account_id=account_id,
            amount=Decimal(amount),
            frequency="monthly",
            next_date=date(2026, 1, 1),
            remaining_count=None,
            memo=None,
        )
        if label_id is not None:
            await repo.set_item_label(session, item.id, label_id)
        await session.commit()
        return item.id


async def test_budget_tool_and_api_agree_on_overridden_one_time_spending_and_income(
    client, monkeypatch
) -> None:
    from app import clock
    from app.agent_tools import read_budget

    monkeypatch.setattr(clock, "today", lambda: date(2026, 2, 1))
    account = await _create_account(client)
    payee = await _create_payee()
    label = await _create_label("Synthetic budget")
    async with SessionFactory() as session:
        for kind, amount in [("bill", "50.00"), ("deposit", "75.00")]:
            item = await services.create_recurring(
                session,
                kind=kind,
                payee_id=payee,
                account_id=account["id"],
                amount=amount,
                frequency="once",
                next_date=date(2026, 2, 28),
                remaining_count=1,
                memo=None,
                label_id=label,
            )
            await services.set_occurrence_amounts(
                session, item, [(date(2026, 2, 28), "123.45")]
            )
    args = {"start": "2026-01-01", "end": "2026-01-31"}
    expected = await client.get("/api/budget", params=args)
    assert expected.status_code == 200, expected.text
    assert expected.json()["outflows"]["planned"] == "0.00"
    assert expected.json()["inflows"]["planned"] == "0.00"
    assert [
        (row["direction"], row["due_date"], row["amount"])
        for row in expected.json()["one_time"]
    ] == [("outflow", "2026-02-28", "123.45"), ("inflow", "2026-02-28", "123.45")]
    events, frames = await _drive(read_budget, "read_budget", args, 805, None)
    done = next(event for event in events if event["type"] == "done")
    assert json.loads(done["content"]) == expected.json()
    assert not any(frame["type"] == "approval_request" for frame in frames)


@pytest.mark.parametrize("decision", ["approved", "denied"])
async def test_budget_only_chat_create_preserves_approval_and_allowance_semantics(
    client, monkeypatch, decision
):
    from app import clock
    from app.agent_tools import create_recurring
    from app.budget_service import build_budget
    from app.models import RecurringItem

    monkeypatch.setattr(clock, "today", lambda: date(2026, 4, 1))
    account = await _create_account(client)
    payee_id = await _create_payee()
    label = (
        await client.post("/api/labels", json={"name": "Household allowance"})
    ).json()
    args = {
        "label_id": label["id"],
        "kind": "bill",
        "budget_only": True,
        "payee_id": payee_id,
        "account_id": account["id"],
        "amount": "100.00",
        "frequency": "monthly",
        "next_date": "2026-01-31",
        "remaining_count": 4,
    }
    _events, frames = await _drive(
        create_recurring, "create_recurring", args, 1, decision
    )
    assert any(frame["type"] == "approval_request" for frame in frames)
    async with SessionFactory() as session:
        items = list((await session.execute(select(RecurringItem))).scalars())
        if decision == "denied":
            assert items == []
        else:
            assert len(items) == 1
            item = items[0]
            assert item.budget_only and item.remaining_count == 1
            assert item.next_date == date(2026, 4, 30)
            budget = await build_budget(session, date(2026, 4, 1), date(2026, 4, 30))
            assert (
                next(
                    row
                    for row in budget.rows
                    if row.direction == "outflow" and row.label_id == label["id"]
                ).reference_amount
                == "100.00"
            )
            assert budget.outflows.actual == "0.00"
            assert (
                await session.execute(text("SELECT count(*) FROM ledger_entries"))
            ).scalar_one() == 0
            purchase = await client.post(
                f"/api/accounts/{account['id']}/ledger",
                json={
                    "date": "2026-04-01",
                    "amount": "40.00",
                    "kind": "withdrawal",
                    "payee": "Synthetic grocery purchase",
                    "label_id": label["id"],
                },
            )
            assert purchase.status_code == 201
            after = await build_budget(session, date(2026, 4, 1), date(2026, 4, 30))
            assert after.outflows.actual == "40.00"


async def test_budget_only_deposit_chat_refuses_before_approval(client):
    from app.agent_tools import create_recurring

    account = await _create_account(client)
    payee_id = await _create_payee()
    events, frames = await _drive(
        create_recurring,
        "create_recurring",
        {
            "kind": "deposit",
            "budget_only": True,
            "payee_id": payee_id,
            "account_id": account["id"],
            "amount": "100.00",
            "frequency": "monthly",
            "next_date": "2026-10-31",
        },
        1,
        None,
    )
    assert not any(frame["type"] == "approval_request" for frame in frames)
    assert "only a bill" in next(
        event["content"] for event in events if event["type"] == "done"
    )


@pytest.mark.parametrize("decision", ["approved", "denied"])
async def test_budget_only_chat_update_denial_does_not_dismiss_history(
    client, monkeypatch, decision
):
    from app import clock
    from app.agent_tools import update_recurring

    monkeypatch.setattr(clock, "today", lambda: date(2026, 4, 1))
    account = await _create_account(client)
    item_id = await _create_recurring(account["id"], await _create_payee())
    await _drive(
        update_recurring,
        "update_recurring",
        {"item_id": item_id, "budget_only": True},
        1,
        decision,
    )
    async with SessionFactory() as session:
        item = await repo.get_recurring(session, item_id)
        occurrences = await repo.list_occurrences(session, item_id)
        assert item.budget_only == (decision == "approved")
        assert item.next_date == (
            date(2026, 4, 1) if decision == "approved" else date(2026, 3, 1)
        )
        assert [row.status.value for row in occurrences] == (
            ["dismissed", "pending"] if decision == "approved" else ["pending"]
        )


async def test_recurring_transfer_tools_approve_destination_and_export_both_legs(
    client,
):
    from app.agent_tools import create_recurring, read_forecast, update_recurring

    source = await _create_account(client, "Synthetic source", "checking")
    destination = await _create_account(client, "Synthetic destination", "savings")
    payee = (
        await client.post("/api/payees", json={"name": "Synthetic transfer"})
    ).json()
    today = clock.today()
    args = {
        "kind": "bill",
        "payee_id": payee["id"],
        "account_id": source["id"],
        "to_account_id": destination["id"],
        "amount": "234.00",
        "frequency": "once",
        "next_date": today.isoformat(),
    }
    events, frames = await _drive(
        create_recurring, "create_recurring", args, 601, "approved"
    )
    assert any(e["type"] == "done" for e in events)
    approval = next(f for f in frames if f["type"] == "approval_request")
    assert f"transfer to account {destination['id']}" in str(approval)
    item = (await client.get("/api/recurring")).json()[0]
    assert item["to_account_id"] == destination["id"]
    compute = _InputComputeClient()
    await _drive(
        read_forecast,
        "read_forecast",
        {"start": today.isoformat(), "end": today.isoformat()},
        602,
        None,
        compute_client=compute,
    )
    rows = [json.loads(line) for line in compute.uploads[0][1].splitlines()]
    txns = [r for r in rows if r["record_type"] == "transaction"]
    assert {r["account_id"] for r in txns} == {source["id"], destination["id"]}
    assert sum(Decimal(r["amount"]) for r in txns) == 0
    await _drive(
        update_recurring,
        "update_recurring",
        {"item_id": item["id"], "clear_destination": True, "payee_id": payee["id"]},
        603,
        "approved",
    )
    assert (await client.get(f"/api/recurring/{item['id']}")).json()[
        "to_account_id"
    ] is None


async def test_recurring_transfer_invalid_destination_is_refused_before_approval(
    client,
):
    from app.agent_tools import create_recurring

    source = await _create_account(client, "Synthetic source", "checking")
    payee = (
        await client.post("/api/payees", json={"name": "Synthetic transfer"})
    ).json()
    events, frames = await _drive(
        create_recurring,
        "create_recurring",
        {
            "kind": "bill",
            "payee_id": payee["id"],
            "account_id": source["id"],
            "to_account_id": source["id"],
            "amount": "100",
            "frequency": "once",
            "next_date": clock.today().isoformat(),
        },
        604,
        None,
    )
    assert not any(f["type"] == "approval_request" for f in frames)
    assert "differ" in str(events)
    assert (await client.get("/api/recurring")).json() == []
