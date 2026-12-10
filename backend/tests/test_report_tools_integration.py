"""Report tools share chat ownership, exact auditing and bounded feedback (#0370)."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from conftest import delete_tables
from sqlalchemy import select

from app import report_tools as tools
from app import reports
from app import repositories as repo
from app.chat_grant import PendingApprovalBroker
from app.config import settings
from app.db import SessionFactory, engine
from app.main import app
from app.models import ChatSession, ChatToolCall, ChatTurn, ChatTurnStatus
from app.tool_runtime import AuditWriter, ChatDataRuntime, Outbox

PAGE = "<!doctype html><html><head><title>Synthetic report</title></head><body><p>old</p><p>old</p></body></html>"
pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean():
    async def clear():
        async with SessionFactory.begin() as session:
            await delete_tables(
                session,
                (
                    "chat_sessions",
                    "chat_turns",
                    "chat_messages",
                    "chat_tool_calls",
                    "chat_reports",
                    "chat_report_revisions",
                ),
            )
        await engine.dispose()

    await clear()
    yield
    await clear()


class RenderOutbox(Outbox):
    def __init__(self, *, respond=True):
        super().__init__()
        self.frames = []
        self.respond = respond
        self.diagnostics = []

    async def put(self, frame):
        self.frames.append(frame)
        if frame.get("type") == "report_updated" and self.respond:
            async with SessionFactory() as session:
                await reports.accept_render(
                    session,
                    session_id=frame["session_id"],
                    revision=frame["revision"],
                    diagnostics=self.diagnostics,
                    navigated=False,
                )
        await super().put(frame)


async def context(*, respond=True):
    async with SessionFactory.begin() as session:
        owner = ChatSession()
        session.add(owner)
        await session.flush()
        turn = ChatTurn(session_id=owner.id)
        session.add(turn)
        await session.flush()
        sid, tid = owner.id, turn.id
    outbox = RenderOutbox(respond=respond)
    runtime = ChatDataRuntime(
        session_factory=SessionFactory,
        settings=settings,
        session_id=sid,
        turn_id=tid,
        approvals=PendingApprovalBroker(),
        outbox=outbox,
        audit=AuditWriter(session_factory=SessionFactory, session_id=sid, turn_id=tid),
    )
    return SimpleNamespace(deps=runtime, tool_call_id=None), outbox


async def call(tool, ctx, **args):
    return json.loads(await tool(ctx, **args))


async def test_create_read_edit_check_preserve_source_and_audit_without_approval():
    ctx, outbox = await context()
    assert (await call(tools.report_read, ctx))["exists"] is False
    assert not (await call(tools.report_check, ctx))["ok"]
    outbox.diagnostics = [
        {
            "level": "error",
            "kind": "error",
            "message": "Synthetic chart error",
            "line": 1,
        }
    ]
    first = await call(tools.report_write, ctx, content=PAGE)
    assert first["ok"] and first["revision"] == 1
    assert first["render"]["status"] == "errors"
    assert first["render"]["diagnostics"][0]["line"] == 1
    for old, new, all_ in [
        ("", "x", False),
        ("missing", "x", False),
        ("old", "new", False),
        ("old", "old", True),
        ("old", '<script>fetch("/api/accounts")</script>', True),
    ]:
        result = await call(
            tools.report_edit,
            ctx,
            expected_revision=1,
            old_string=old,
            new_string=new,
            replace_all=all_,
        )
        assert not result["ok"] and not result["stored"]
    assert (await call(tools.report_read, ctx))["revision"] == 1
    outbox.diagnostics = []
    revised = await call(
        tools.report_edit,
        ctx,
        expected_revision=1,
        old_string="old",
        new_string="new",
        replace_all=True,
    )
    assert revised["revision"] == 2 and revised["render"]["status"] == "ok"
    assert not (
        await call(
            tools.report_edit,
            ctx,
            expected_revision=1,
            old_string="old",
            new_string="x",
        )
    )["ok"]
    assert not (await call(tools.report_write, ctx, content=PAGE, expected_revision=0))[
        "ok"
    ]
    assert "old" in (await call(tools.report_read, ctx, revision=1))["content"]
    assert "new" in (await call(tools.report_read, ctx))["content"]
    assert not (await call(tools.report_read, ctx, start_line=0))["ok"]
    checked = await call(tools.report_check, ctx, revision=2)
    assert checked["revision"] == 2 and checked["render"]["status"] == "ok"
    assert checked["review"]["total_findings"] == 0
    assert not any(frame["type"] == "approval_request" for frame in outbox.frames)
    starts = [f for f in outbox.frames if f["type"] == "tool"]
    assert all(
        "content" not in f["args"] and "old_string" not in f["args"] for f in starts
    )
    async with SessionFactory() as session:
        audits = list(
            (
                await session.scalars(
                    select(ChatToolCall).where(
                        ChatToolCall.session_id == ctx.deps.session_id
                    )
                )
            ).all()
        )
    assert all(a.kind == "report" and a.human_decision == "none" for a in audits)
    assert all(a.terminal_status in ("succeeded", "failed") for a in audits)
    assert any(a.args.get("content") == PAGE for a in audits)


async def test_missing_browser_is_truthful_and_check_can_receive_late_feedback(
    monkeypatch,
):
    ctx, outbox = await context(respond=False)
    monkeypatch.setattr(tools, "RENDER_WAIT_SECONDS", 0.001)
    result = await call(tools.report_write, ctx, content=PAGE)
    assert result["stored"] and result["render"]["status"] == "not_rendered"
    assert not reports.render_broker._waiters
    assert (await call(tools.report_check, ctx, wait=False))["render"][
        "status"
    ] == "pending"
    outbox.respond = True
    assert (await call(tools.report_check, ctx))["render"]["status"] == "ok"
    assert not reports.render_broker._waiters


async def test_cancelled_turn_cannot_save_and_other_session_cannot_read_revision():
    ctx, _ = await context()
    other, _ = await context()
    await call(tools.report_write, ctx, content=PAGE)
    assert not (await call(tools.report_read, other, revision=1))["exists"]
    async with SessionFactory.begin() as session:
        turn = await session.get(ChatTurn, ctx.deps.turn_id)
        turn.status = ChatTurnStatus.CANCELLED
    assert not (await call(tools.report_write, ctx, content=PAGE, expected_revision=1))[
        "ok"
    ]
    async with SessionFactory() as session:
        assert (
            await repo.get_session_report(session, ctx.deps.session_id)
        ).current_revision == 1


async def test_feedback_api_bounds_and_revision_scoping():
    ctx, _ = await context()
    await call(tools.report_write, ctx, content=PAGE)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        path = f"/api/chat/sessions/{ctx.deps.session_id}/report/revisions/1/render"
        for data in (
            {
                "diagnostics": [
                    {"level": "error", "kind": "error", "message": "x" * 1001}
                ]
            },
            {"diagnostics": [{}] * 101},
            {"invented": True},
        ):
            assert (await client.post(path, json=data)).status_code == 422
        assert (await client.post(path, json={"navigated": True})).json() == {
            "status": "blocked"
        }
        assert (
            await client.post(path.replace("/1/render", "/99/render"), json={})
        ).status_code == 404
        async with SessionFactory.begin() as session:
            owner = await session.get(ChatSession, ctx.deps.session_id)
            owner.archived = True
        assert (await client.post(path, json={})).status_code == 404


async def test_broker_multiple_waiters_timeout_and_cancel_do_not_leak():
    broker = reports.RenderBroker()
    first, second = broker.expect(1, 1), broker.expect(1, 1)
    broker.resolve(2, 1)
    assert not first.done()
    broker.resolve(1, 1)
    await asyncio.gather(broker.wait(1, 1, first, 1), broker.wait(1, 1, second, 1))
    future = broker.expect(1, 2)
    await broker.wait(1, 2, future, 0)
    assert future.cancelled() and not broker._waiters
    future = broker.expect(1, 3)
    future.cancel()
    broker.resolve(1, 3)
    assert not broker._waiters


async def test_model_calls_keep_raw_arguments_and_report_kind_before_validation():
    from pydantic_ai import Agent
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import FunctionModel

    from app.tool_audit import ExactToolAuditCapability

    ctx, _ = await context()
    for invalid in (False, True):
        calls = 0

        def model(messages, info, invalid=invalid):
            nonlocal calls
            calls += 1
            if calls == 1:
                return ModelResponse(
                    [
                        ToolCallPart(
                            "report_edit" if invalid else "report_write",
                            {
                                "expected_revision": 0,
                                "old_string": "x",
                                "new_string": "y",
                            }
                            if invalid
                            else {"content": PAGE},
                            tool_call_id=f"report-{invalid}",
                        )
                    ]
                )
            return ModelResponse([TextPart("Done")])

        agent = Agent(
            model=FunctionModel(model),
            deps_type=ChatDataRuntime,
            capabilities=[ExactToolAuditCapability()],
        )
        agent.tool(tools.report_write)
        agent.tool(tools.report_edit)
        await agent.run("Synthetic report", deps=ctx.deps)
    async with SessionFactory() as session:
        rows = list(
            (
                await session.scalars(select(ChatToolCall).order_by(ChatToolCall.id))
            ).all()
        )
    assert len(rows) == 2
    assert rows[0].args == {"content": PAGE}
    assert rows[0].kind == "report" and rows[0].terminal_status == "succeeded"
    assert rows[1].kind == "report" and rows[1].terminal_status == "invalid"


async def test_database_failure_is_audited_and_does_not_report_success(monkeypatch):
    ctx, _ = await context()

    async def unavailable(*args, **kwargs):
        raise RuntimeError("synthetic database unavailable")

    monkeypatch.setattr(reports, "save_revision", unavailable)
    with pytest.raises(RuntimeError, match="synthetic database"):
        await tools.report_write(ctx, content=PAGE)
    async with SessionFactory() as session:
        audit = (await session.scalars(select(ChatToolCall))).one()
        assert audit.terminal_status == "failed" and audit.error_code == "RuntimeError"
        assert await repo.get_session_report(session, ctx.deps.session_id) is None


async def test_feedback_failure_after_commit_keeps_an_accepted_write_truthful(
    monkeypatch,
):
    ctx, _ = await context()

    async def unavailable(*args, **kwargs):
        raise RuntimeError("synthetic feedback unavailable")

    monkeypatch.setattr(tools, "_feedback", unavailable)
    result = await call(tools.report_write, ctx, content=PAGE)
    assert result["ok"] and result["stored"] and result["revision"] == 1
    assert result["render"]["status"] == "not_rendered"
    assert result["render"]["feedback_error"] == "RuntimeError"
    async with SessionFactory() as session:
        assert (
            await repo.get_session_report_revision(session, ctx.deps.session_id, 1)
        ).content == PAGE
