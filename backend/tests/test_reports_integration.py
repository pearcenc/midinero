"""SQLite report ownership, atomic revisions and retained bounds (#0369)."""

import asyncio

import pytest
from conftest import delete_tables
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app import reports
from app import repositories as repo
from app.db import SessionFactory, engine
from app.models import ChatReportRevision, ChatSession, ChatTurn
from app.report_review import MAX_REPORT_BYTES, Manifest

PAGE = "<!doctype html><html><head><title>Synthetic</title></head><body><p>Summary</p></body></html>"
pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean():
    async def clear():
        async with SessionFactory.begin() as session:
            await delete_tables(
                session,
                (
                    "chat_sessions",
                    "chat_reports",
                    "chat_report_revisions",
                    "chat_turns",
                    "chat_messages",
                    "chat_tool_calls",
                ),
            )
        await engine.dispose()

    await clear()
    yield
    await clear()


async def owners():
    async with SessionFactory.begin() as session:
        first, second = ChatSession(), ChatSession()
        session.add_all([first, second])
        await session.flush()
        turn = ChatTurn(session_id=first.id)
        session.add(turn)
        await session.flush()
        return first.id, second.id, turn.id


async def save(session, owner, expected=0, **changes):
    return await reports.save_revision(
        session,
        session_id=owner,
        expected_revision=expected,
        content=changes.pop("content", PAGE),
        manifest=Manifest(),
        **changes,
    )


async def test_restart_ownership_conflicts_and_refused_revision_keep_accepted_source():
    owner, other, turn = await owners()
    async with SessionFactory.begin() as session:
        stored = await save(session, owner, title="Synthetic report", turn_id=turn)
        assert stored.revision == 1
        assert stored.bytes == len(PAGE.encode())
    async with SessionFactory.begin() as session:
        assert (await repo.get_session_report(session, owner)).current_revision == 1
        assert await repo.get_session_report_revision(session, other, 1) is None
        stored = await repo.get_session_report_revision(session, owner, 1)
        assert stored.content == PAGE
        assert stored.title == "Synthetic report"
        assert stored.turn_id == turn
        assert stored.render_status == "pending"
        with pytest.raises(reports.ReportConflict):
            await save(session, owner)
        with pytest.raises(reports.ReportRefused) as refused:
            await save(
                session,
                owner,
                1,
                content=PAGE.replace(
                    "</body>", '<script>fetch("/api/accounts")</script></body>'
                ),
            )
        assert refused.value.findings
    async with SessionFactory.begin() as session:
        assert (await repo.get_session_report(session, owner)).current_revision == 1
        assert (
            await repo.get_session_report_revision(session, owner, 1)
        ).content == PAGE
        with pytest.raises(reports.ReportConflict):
            await save(session, other, turn_id=turn)
        assert await repo.get_session_report(session, other) is None
        with pytest.raises(reports.ReportConflict):
            await save(session, 999999)
        await session.execute(delete(ChatTurn).where(ChatTurn.id == turn))
    async with SessionFactory.begin() as session:
        assert (
            await repo.get_session_report_revision(session, owner, 1)
        ).turn_id is None
        owner_row = await session.get(ChatSession, owner)
        owner_row.archived = True
    async with SessionFactory.begin() as session:
        assert await repo.get_session_report(session, owner) is None
        assert await repo.get_session_report_revision(session, owner, 1) is None
        with pytest.raises(reports.ReportConflict):
            await save(session, owner, 1)
        await session.execute(delete(ChatSession).where(ChatSession.id == owner))
    async with SessionFactory() as session:
        assert (
            await session.scalar(select(func.count()).select_from(ChatReportRevision))
            == 0
        )


async def test_only_one_concurrent_writer_claims_each_revision():
    owner, _, _ = await owners()

    async def writer(expected):
        async with SessionFactory.begin() as session:
            try:
                return (await save(session, owner, expected)).revision
            except reports.ReportConflict:
                return "conflict"

    for expected in (0, 1):
        results = await asyncio.gather(writer(expected), writer(expected))
        assert results.count(expected + 1) == 1
        assert results.count("conflict") == 1
    async with SessionFactory() as session:
        assert (await repo.get_session_report(session, owner)).current_revision == 2
        assert (
            await session.scalar(select(func.count()).select_from(ChatReportRevision))
            == 2
        )


async def test_bounds_pruning_and_transaction_rollback():
    owner, _, _ = await owners()
    async with SessionFactory.begin() as session:
        for expected in range(reports.MAX_REVISIONS + 2):
            await save(session, owner, expected)
        assert await repo.get_session_report_revision(session, owner, 2) is None
        assert (await repo.get_session_report_revision(session, owner, 3)).revision == 3
        assert (
            await session.scalar(select(func.count()).select_from(ChatReportRevision))
            == reports.MAX_REVISIONS
        )
    async with SessionFactory() as session:
        await save(session, owner, reports.MAX_REVISIONS + 2)
        await session.rollback()
    async with SessionFactory.begin() as session:
        assert (
            await repo.get_session_report(session, owner)
        ).current_revision == reports.MAX_REVISIONS + 2
        assert await repo.get_session_report_revision(session, owner, 3) is not None
        assert (
            await repo.get_session_report_revision(
                session, owner, reports.MAX_REVISIONS + 3
            )
            is None
        )
        for changes in ({"expected": -1}, {"title": "x" * 201}):
            expected = changes.pop("expected", reports.MAX_REVISIONS + 2)
            with pytest.raises(ValueError):
                await save(session, owner, expected, **changes)
        with pytest.raises(reports.ReportRefused):
            await save(
                session,
                owner,
                reports.MAX_REVISIONS + 2,
                content="é" * (MAX_REPORT_BYTES // 2 + 1),
            )


@pytest.mark.parametrize(
    "values",
    [
        {"bytes": 1},
        {"content": "é" * 500001, "bytes": 1000002},
        {"title": "x" * 201},
        {"revision": 0},
        {"render_status": "invented"},
    ],
)
async def test_database_enforces_report_bounds_even_without_service(values):
    owner, _, _ = await owners()
    async with SessionFactory.begin() as session:
        stored = await save(session, owner)
        report_id = stored.report_id
    async with SessionFactory() as session:
        fields = {
            "report_id": report_id,
            "revision": 2,
            "content": PAGE,
            "bytes": len(PAGE.encode()),
            "review_findings": [],
        }
        fields.update(values)
        session.add(ChatReportRevision(**fields))
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()


async def test_loaded_report_reflects_append_in_same_session():
    owner, _, _ = await owners()
    async with SessionFactory.begin() as session:
        await save(session, owner)
        report = await repo.get_session_report(session, owner)
        await save(session, owner, 1)
        assert report.current_revision == 2


async def test_frame_serving_checks_ownership_review_and_test_bypass(
    monkeypatch, tmp_path
):
    import httpx

    from app.api import reports as api
    from app.main import app

    owner, other, _ = await owners()
    async with SessionFactory.begin() as session:
        await save(session, owner)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost:5173"
    ) as client:
        path = f"/api/chat/sessions/{owner}/report/revisions/1/frame"
        response = await client.get(
            path, params={"channel": "synthetic-channel", "mask": "true"}
        )
        assert response.status_code == 200
        assert "srcdoc=" in response.text
        assert "report-child" in response.text
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert "frame-src 'none'" in response.headers["content-security-policy"]
        assert (
            "http://localhost:5173/report-runtime/"
            in response.headers["content-security-policy"]
        )
        assert (
            await client.get(path.replace(f"/{owner}/", f"/{other}/"))
        ).status_code == 404
        assert (
            await client.get(path, params={"channel": "<script>"})
        ).status_code == 422
        async with SessionFactory.begin() as session:
            await repo.append_report_revision(
                session,
                session_id=owner,
                expected_revision=1,
                content=PAGE.replace(
                    "</body>", '<script>fetch("/api/accounts")</script></body>'
                ),
                title=None,
                findings=[],
                turn_id=None,
                keep=50,
            )
        path2 = path.replace("/1/frame", "/2/frame")
        assert "fails the current safety review" in (await client.get(path2)).text
        reports.mark_unreviewed(owner, 2)
        assert "fails the current safety review" in (await client.get(path2)).text
        monkeypatch.setattr(api.settings, "test_mode", True)
        assert "srcdoc=" in (await client.get(path2)).text
        reports.clear_unreviewed()
        assert not reports.is_unreviewed(owner, 2)
        async with SessionFactory.begin() as session:
            await repo.append_report_revision(
                session,
                session_id=owner,
                expected_revision=2,
                content="<p>No explicit head</p>",
                title=None,
                findings=[],
                turn_id=None,
                keep=50,
            )
        reports.mark_unreviewed(owner, 3)
        assert (
            await client.get(path.replace("/1/frame", "/3/frame"))
        ).status_code == 422
        reports.clear_unreviewed()


def test_runtime_manifest_is_selected_and_missing_build_fails_closed(tmp_path):
    assert (
        reports.load_manifest("").kind_of("/report-runtime/echarts.min.js") == "script"
    )
    assert not reports.load_manifest(str(tmp_path)).files
    runtime = tmp_path / "report-runtime"
    runtime.mkdir()
    (runtime / "manifest.json").write_text("invalid")
    assert not reports.load_manifest(str(tmp_path)).files
    (runtime / "manifest.json").write_text(
        '{"files": [{"path": "/report-runtime/local.js", "kind": "script", "version": "1", "sha256": "abc"}]}'
    )
    assert (
        reports.load_manifest(str(tmp_path)).kind_of("/report-runtime/local.js")
        == "script"
    )


async def test_metadata_and_source_reads_are_session_scoped_and_hide_code_by_default():
    import httpx

    from app.main import app

    owner, other, _ = await owners()
    async with SessionFactory.begin() as session:
        await save(session, owner)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        path = f"/api/chat/sessions/{owner}/report"
        metadata = await client.get(path)
        assert metadata.status_code == 200
        assert metadata.json()["revision"] == 1
        assert "content" not in metadata.json()
        assert metadata.json()["revisions"] == [
            {"revision": 1, "title": None, "render_status": "pending"}
        ]
        selected = await client.get(path + "/revisions/1")
        assert selected.status_code == 200
        assert selected.json()["revision"] == 1
        assert "content" not in selected.json()
        assert (await client.get(path + "/revisions/2")).status_code == 404
        assert (
            await client.get(f"/api/chat/sessions/{other}/report/revisions/1")
        ).status_code == 404
        assert (await client.get(path + "/revisions/1/source")).json() == {
            "revision": 1,
            "content": PAGE,
        }
        assert (await client.get(path + "/revisions/2/source")).status_code == 404
        assert (
            await client.get(f"/api/chat/sessions/{other}/report")
        ).status_code == 404
        async with SessionFactory.begin() as session:
            stored = await session.get(ChatSession, owner)
            stored.archived = True
        assert (await client.get(path)).status_code == 404
        assert (await client.get(path + "/revisions/1/source")).status_code == 404
        assert (await client.get(path + "/revisions/1")).status_code == 404
