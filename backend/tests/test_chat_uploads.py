"""Chat uploads: name cleaning, type sniffing, storage and the API (#0413).

The pure helpers and the folder sandbox need no database; the API cases run
against the disposable test file like every integration test.
"""

from __future__ import annotations

import base64
import json
import os
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from conftest import configure_codex, delete_tables

from app import config as config_module
from app import sandbox
from app.agent_tools import SandboxToolResult, run_python, write_file
from app.chat_uploads import (
    MAX_NAME_LENGTH,
    clean_upload_name,
    detect_importable,
    is_upload_path,
    sniff_media_type,
    upload_path,
)
from app.sandbox import LocalSandbox, UploadTooLargeError
from app.tool_runtime import ChatDataRuntime, Outbox

_HAS_DB = bool(os.environ.get("MIDINERO_DATABASE_URL"))

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
QFX_V1 = b"OFXHEADER:100\r\nDATA:OFXSGML\r\nVERSION:102\r\n\r\n<OFX><SIGNONMSGSRSV1>"
QFX_V2 = b'<?xml version="1.0"?>\n<?OFX OFXHEADER="200" VERSION="220"?>\n<OFX>'


# ---- names (pure) ------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    [
        ("receipts.csv", "receipts.csv"),
        ("../../etc/passwd", "passwd"),
        ("/abs/path/report.json", "report.json"),
        ("C:\\Users\\me\\Statement March.qfx", "Statement_March.qfx"),
        ("na\x00me.txt", "name.txt"),
        ("..", "upload"),
        ("", "upload"),
        (".hidden", "hidden"),
        ("weird $%^ name!!.csv", "weird_name_.csv"),
        ("café.txt", "caf_.txt"),
    ],
)
def test_names_are_cleaned(raw: str, cleaned: str) -> None:
    assert clean_upload_name(raw) == cleaned


def test_a_long_name_is_capped_keeping_its_extension() -> None:
    name = clean_upload_name("x" * 500 + ".csv")
    assert len(name) == MAX_NAME_LENGTH and name.endswith(".csv")


def test_a_collision_gets_a_suffix_before_the_extension() -> None:
    taken = {"data.csv", "data-2.csv"}
    assert clean_upload_name("data.csv", taken) == "data-3.csv"
    assert clean_upload_name("notes", {"notes"}) == "notes-2"
    long = clean_upload_name("y" * 500 + ".csv")
    suffixed = clean_upload_name("y" * 500 + ".csv", {long})
    assert len(suffixed) <= MAX_NAME_LENGTH and suffixed.endswith("-2.csv")


def test_upload_paths() -> None:
    assert upload_path("a.csv") == "/workspace/uploads/a.csv"
    assert is_upload_path("/workspace/uploads/a.csv")
    assert is_upload_path("uploads/a.csv")
    assert not is_upload_path("/workspace/uploads")
    assert not is_upload_path("/workspace/inputs/a.jsonl")
    assert not is_upload_path("/workspace/uploads/../x")


# ---- types (pure) ------------------------------------------------------------


@pytest.mark.parametrize(
    ("head", "name", "media_type"),
    [
        (PNG, "a.bin", "image/png"),
        (b"\xff\xd8\xff\xe0rest", "a.png", "image/jpeg"),
        (b"GIF89a....", "x", "image/gif"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "x", "image/webp"),
        (b"%PDF-1.7\n", "x.txt", "application/pdf"),
        (b"PK\x03\x04", "x", "application/zip"),
        (b"\x1f\x8b\x08", "x", "application/gzip"),
        (b"a,b\n1,2\n", "x.csv", "text/csv"),
        (b'{"a": 1}', "x.json", "application/json"),
        (b"<root/>", "x.xml", "application/xml"),
        (b"hello", "x.weird", "text/plain"),
        (b"caf\xc3", "x.txt", "text/plain"),
        (b"Montr\xe9al,12.00\n", "x.csv", "text/csv"),
        (b"\x00\x01\x02\x03", "x.csv", "application/octet-stream"),
        (bytes(range(128, 256)) * 4, "x", "application/octet-stream"),
        (QFX_V1, "statement.txt", "application/x-ofx"),
    ],
)
def test_types_are_sniffed_from_the_first_bytes(
    head: bytes, name: str, media_type: str
) -> None:
    assert sniff_media_type(head, name) == media_type


@pytest.mark.parametrize(
    ("head", "importable"),
    [
        (QFX_V1, "ofx"),
        (b"\xef\xbb\xbf\r\n" + QFX_V1, "ofx"),
        (QFX_V2, "ofx"),
        (b"<OFX><BANKMSGSRSV1>", "ofx"),
        (b"date,amount\n2026-01-01,OFXHEADER:\n", None),
        (b"<?xml version='1.0'?><root/>", None),
        (PNG, None),
    ],
)
def test_ofx_is_detected_from_content(head: bytes, importable: str | None) -> None:
    assert detect_importable(head) == importable


# ---- the folder: storage and read-only (#0413) ---------------------------------


class _Host:
    kind = "fake"

    def __init__(self, result: dict[str, Any]) -> None:
        self.jobs: list[dict[str, Any]] = []
        self.result = result

    async def info(self) -> dict[str, Any]:
        return {}

    async def run(self, session_key: str, job: dict[str, Any]) -> dict[str, Any]:
        self.jobs.append(job)
        return {
            "status": "completed",
            "exit_code": 0,
            "stdout": "",
            "stderr": "",
            "truncated": False,
            "changed": {},
            "deleted": [],
            **self.result,
        }

    async def close(self) -> None:
        return None


async def _record_start(**_: Any) -> int:
    return 1


async def _invoke(tool: Any, box: Any, **kwargs: Any) -> dict[str, Any]:
    deps = ChatDataRuntime(
        session_factory=None,  # type: ignore[arg-type]
        settings=SimpleNamespace(),
        session_id=1,
        approvals=None,  # type: ignore[arg-type]
        outbox=Outbox(),
        audit=SimpleNamespace(record_start=_record_start),
        sandbox=box,
        sandbox_backend="pyodide",
    )
    result = await tool(SimpleNamespace(deps=deps, tool_call_id=None), **kwargs)
    assert isinstance(result, SandboxToolResult)
    return result.model_dump()


async def test_an_upload_is_written_as_is(tmp_path: Path) -> None:
    box = LocalSandbox(tmp_path / "chat", None)
    await box.store_upload("a.csv", b"x,y\n1,2\n", max_file_bytes=100)
    assert (tmp_path / "chat/uploads/a.csv").read_bytes() == b"x,y\n1,2\n"
    assert not list((tmp_path / "chat/uploads").glob(".*.tmp"))
    await box.remove_upload("a.csv")
    assert not (tmp_path / "chat/uploads/a.csv").exists()


async def test_the_per_file_and_workspace_caps_refuse_an_upload(tmp_path: Path) -> None:
    box = LocalSandbox(tmp_path / "chat", None, max_workspace_bytes=100)
    with pytest.raises(UploadTooLargeError, match="at most 10 bytes"):
        await box.store_upload("big.bin", b"x" * 11, max_file_bytes=10)
    await box.store_upload("one.bin", b"x" * 60, max_file_bytes=100)
    with pytest.raises(UploadTooLargeError, match="workspace"):
        await box.store_upload("two.bin", b"x" * 60, max_file_bytes=100)
    # Uploads are never pruned to make room.
    assert (tmp_path / "chat/uploads/one.bin").exists()
    assert not (tmp_path / "chat/uploads/two.bin").exists()


async def test_published_inputs_are_pruned_to_make_room(tmp_path: Path) -> None:
    box = LocalSandbox(tmp_path / "chat", None, max_workspace_bytes=100)
    (tmp_path / "chat/inputs").mkdir(parents=True)
    (tmp_path / "chat/inputs/forecast_old.jsonl").write_bytes(b"r" * 60)
    await box.store_upload("data.csv", b"d" * 60, max_file_bytes=100)
    assert not (tmp_path / "chat/inputs/forecast_old.jsonl").exists()
    assert (tmp_path / "chat/uploads/data.csv").exists()


async def test_write_file_refuses_the_uploads_folder(tmp_path: Path) -> None:
    box = LocalSandbox(tmp_path / "chat", None)
    result = await _invoke(
        write_file, box, path="/workspace/uploads/a.csv", content="overwrite"
    )
    assert not result["ok"] and "read-only" in result["error"]


async def test_a_run_cannot_change_or_delete_an_upload(tmp_path: Path) -> None:
    host = _Host(
        {
            "changed": {
                "uploads/a.csv": base64.b64encode(b"tampered").decode(),
                "out.txt": base64.b64encode(b"ok").decode(),
            },
            "deleted": ["uploads/b.csv"],
        }
    )
    box = LocalSandbox(tmp_path / "chat", host)  # type: ignore[arg-type]
    await box.store_upload("a.csv", b"original", max_file_bytes=100)
    await box.store_upload("b.csv", b"keep", max_file_bytes=100)
    result = await _invoke(run_python, box, code="1")
    # The run saw the uploads under /workspace/uploads.
    assert set(host.jobs[0]["files"]) == {"uploads/a.csv", "uploads/b.csv"}
    assert (tmp_path / "chat/uploads/a.csv").read_bytes() == b"original"
    assert (tmp_path / "chat/uploads/b.csv").read_bytes() == b"keep"
    assert (tmp_path / "chat/out.txt").read_bytes() == b"ok"
    assert "/workspace/uploads were discarded" in result["stderr"]


# ---- the API -----------------------------------------------------------------

api = pytest.mark.skipif(not _HAS_DB, reason="MIDINERO_DATABASE_URL not set")


@pytest.fixture
async def client(monkeypatch: pytest.MonkeyPatch) -> Any:
    from app.db import engine
    from app.main import app

    configure_codex(monkeypatch)
    from app.db import SessionFactory

    async with SessionFactory() as session:
        await delete_tables(
            session,
            (
                "ledger_entries",
                "imports",
                "import_batches",
                "account_identifiers",
                "accounts",
                "chat_uploads",
            ),
        )
        await session.commit()
    await engine.dispose()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    await engine.dispose()


async def _chat(client: Any) -> dict[str, Any]:
    response = await client.post("/api/chat/sessions", json={"tools_enabled": True})
    assert response.status_code == 201, response.text
    return response.json()


async def _upload(client: Any, chat_id: int, *files: tuple[str, bytes]) -> Any:
    return await client.post(
        f"/api/chat/sessions/{chat_id}/uploads",
        files=[
            ("files", (name, data, "application/octet-stream")) for name, data in files
        ],
    )


def _folder(chat: dict[str, Any]) -> Path:
    folder = sandbox.session_folder(config_module.settings, uuid.UUID(chat["uid"]))
    assert folder is not None
    return folder


@api
async def test_upload_list_and_delete_with_the_chat(client: Any) -> None:
    chat = await _chat(client)
    response = await _upload(
        client, chat["id"], ("../data.csv", b"a,b\n1,2\n"), ("data.csv", PNG)
    )
    assert response.status_code == 201, response.text
    first, second = response.json()
    assert first["name"] == "data.csv" and second["name"] == "data-2.csv"
    assert first["path"] == "/workspace/uploads/data.csv"
    assert first["media_type"] == "text/csv" and second["media_type"] == "image/png"
    assert first["size_bytes"] == 8 and len(first["sha256"]) == 64
    assert first["message_id"] is None and first["importable"] is None
    assert first["in_sandbox"] is True and first["sandbox_notice"] is None
    folder = _folder(chat)
    assert (folder / "uploads/data.csv").read_bytes() == b"a,b\n1,2\n"

    listed = (await client.get(f"/api/chat/sessions/{chat['id']}/uploads")).json()
    assert [u["name"] for u in listed] == ["data.csv", "data-2.csv"]

    removed = await client.delete(
        f"/api/chat/sessions/{chat['id']}/uploads/{second['id']}"
    )
    assert removed.status_code == 204
    assert not (folder / "uploads/data-2.csv").exists()

    assert (await client.delete(f"/api/chat/sessions/{chat['id']}")).status_code == 204
    assert not folder.exists()
    other = await _chat(client)
    gone = await client.get(f"/api/chat/sessions/{chat['id']}/uploads")
    assert gone.status_code == 404
    assert (await client.get(f"/api/chat/sessions/{other['id']}/uploads")).json() == []


@api
async def test_an_upload_that_does_not_fit_is_refused_with_413(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config_module.settings, "chat_upload_max_bytes", 10)
    chat = await _chat(client)
    refused = await _upload(
        client, chat["id"], ("ok.txt", b"fine"), ("big.txt", b"x" * 11)
    )
    assert refused.status_code == 413
    assert "at most 10 bytes" in refused.json()["detail"]
    # All or nothing: the file before it is removed again.
    assert (await client.get(f"/api/chat/sessions/{chat['id']}/uploads")).json() == []
    assert not (_folder(chat) / "uploads/ok.txt").exists()

    monkeypatch.setattr(config_module.settings, "chat_upload_max_bytes", 1000)
    monkeypatch.setattr(config_module.settings, "sandbox_workspace_max_bytes", 100)
    assert (await _upload(client, chat["id"], ("a.bin", b"x" * 60))).status_code == 201
    over = await _upload(client, chat["id"], ("b.bin", b"x" * 60))
    assert over.status_code == 413 and "workspace" in over.json()["detail"]


@api
async def test_an_upload_from_another_chat_cannot_be_deleted(client: Any) -> None:
    mine, theirs = await _chat(client), await _chat(client)
    upload = (await _upload(client, theirs["id"], ("a.txt", b"a"))).json()[0]
    response = await client.delete(
        f"/api/chat/sessions/{mine['id']}/uploads/{upload['id']}"
    )
    assert response.status_code == 404


@api
async def test_a_read_only_user_may_upload(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = await _chat(client)
    monkeypatch.setattr(config_module.settings, "identity_anonymous_role", "ReadOnly")
    assert (await client.get("/api/identity")).json()["role"] == "ReadOnly"
    response = await _upload(client, chat["id"], ("a.txt", b"a"))
    assert response.status_code == 201, response.text


@api
async def test_on_pyvisor_the_upload_says_data_files_need_the_local_sandbox(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        config_module.settings, "pyvisor_base_url", "https://pyvisor.test"
    )
    chosen = await client.patch(
        "/api/settings/agent-tools", json={"sandbox_backend": "pyvisor"}
    )
    assert chosen.status_code == 200
    try:
        chat = await _chat(client)
        upload = (await _upload(client, chat["id"], ("a.csv", b"a"))).json()[0]
        assert upload["in_sandbox"] is False
        assert "local sandbox" in upload["sandbox_notice"]
    finally:
        await client.patch(
            "/api/settings/agent-tools", json={"sandbox_backend": "pyodide"}
        )


# ---- sending uploads with a message (#0414) ------------------------------------


def _canned_reply(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Answer every turn with one canned reply; record the text the agent got."""
    from app.api import chat as chat_api

    seen: list[str] = []

    async def fake_run(_chat: Any, _prior: Any, text: str, *_args: Any, **_kw: Any):
        seen.append(text)
        yield {"type": "done", "content": "ok"}

    monkeypatch.setattr(chat_api, "run_agent_response", fake_run)
    return seen


async def _send(client: Any, chat_id: int, body: dict[str, Any]) -> Any:
    async with client.stream(
        "POST", f"/api/chat/sessions/{chat_id}/messages", json=body
    ) as response:
        await response.aread()
        return response


@api
async def test_a_message_of_attachments_alone_keeps_its_chips(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _canned_reply(monkeypatch)
    chat = await _chat(client)
    upload = (await _upload(client, chat["id"], ("receipt.png", PNG))).json()[0]
    sent = await _send(
        client, chat["id"], {"content": "", "upload_ids": [upload["id"]]}
    )
    assert sent.status_code == 200
    messages = (await client.get(f"/api/chat/sessions/{chat['id']}/messages")).json()
    user = next(m for m in messages if m["role"] == "user")
    assert [u["name"] for u in user["uploads"]] == ["receipt.png"]
    assert user["uploads"][0]["message_id"] == user["id"]
    assistant = next(m for m in messages if m["role"] == "assistant")
    assert assistant["uploads"] == []
    # Titled by the attachment when there is no text.
    sessions = (await client.get("/api/chat/sessions")).json()
    assert next(s for s in sessions if s["id"] == chat["id"])["title"] == "receipt.png"
    # A sent upload stays with the chat, and cannot be sent again.
    removed = await client.delete(
        f"/api/chat/sessions/{chat['id']}/uploads/{upload['id']}"
    )
    assert removed.status_code == 409
    again = await _send(
        client, chat["id"], {"content": "x", "upload_ids": [upload["id"]]}
    )
    assert again.status_code == 422


@api
async def test_an_upload_from_another_chat_is_refused(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _canned_reply(monkeypatch)
    mine, theirs = await _chat(client), await _chat(client)
    upload = (await _upload(client, theirs["id"], ("a.csv", b"a"))).json()[0]
    refused = await _send(
        client, mine["id"], {"content": "hi", "upload_ids": [upload["id"]]}
    )
    assert refused.status_code == 422
    empty = await _send(client, mine["id"], {"content": "  "})
    assert empty.status_code == 422
    # Nothing was recorded for the refused turn.
    assert (await client.get(f"/api/chat/sessions/{mine['id']}/messages")).json() == []


# ---- what the agent is told (#0415) ---------------------------------------------


def test_the_note_names_each_attachment_and_never_its_contents() -> None:
    from app.chat_uploads import UPLOAD_NOTE_HEADER, upload_note, with_upload_note

    assert upload_note([]) == ""
    assert with_upload_note("hello", []) == "hello"
    note = with_upload_note(
        "Total by merchant?", [("a.csv", "text/csv", 2048), ("r.png", "image/png", 5)]
    )
    assert note == (
        "Total by merchant?\n\n"
        f"{UPLOAD_NOTE_HEADER}\n"
        "- /workspace/uploads/a.csv (text/csv, 2.0 KB)\n"
        "- /workspace/uploads/r.png (image/png, 5 B)"
    )
    assert with_upload_note(
        "  ", [("big.bin", "application/zip", 3 * 1024 * 1024)]
    ) == (
        f"{UPLOAD_NOTE_HEADER}\n- /workspace/uploads/big.bin (application/zip, 3.0 MB)"
    )


@pytest.mark.parametrize("backend", ["pyodide", "pyvisor"])
def test_each_backend_prompt_has_its_own_uploads_paragraph(
    monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    import app.agent as agent_mod

    configure_codex(monkeypatch)
    agent = agent_mod.build_agent(tools_enabled=True, sandbox_backend=backend)
    assert agent is not None
    prompt = "\n".join(str(p) for p in agent._system_prompts)
    assert "call open_import" in prompt
    assert "no name, address, account number or other PII from an upload" in prompt
    if backend == "pyodide":
        assert "/workspace/uploads" in prompt
        assert "nothing can change that folder" in prompt
        assert "print only what the answer needs" in prompt
    else:
        assert "Pyvisor does not receive uploads" in prompt
        assert "need the local sandbox" in prompt
    tool_free = agent_mod.build_agent(tools_enabled=False)
    assert tool_free is not None
    assert "cannot open files the user attaches" in str(tool_free._system_prompts)


async def test_read_file_previews_an_upload(tmp_path: Path) -> None:
    from app.agent_tools import read_file
    from app.sandbox_inputs import MAX_INPUT_PREVIEW_LINES

    box = LocalSandbox(tmp_path / "chat", None)
    rows = "".join(f"row {i}\n" for i in range(500)).encode()
    await box.store_upload("big.csv", rows, max_file_bytes=len(rows))
    preview = await _invoke(read_file, box, path="/workspace/uploads/big.csv")
    assert preview["ok"] and preview["lines_returned"] == MAX_INPUT_PREVIEW_LINES
    assert preview["next_line"] is None and "run_python" in preview["guidance"]
    for kwargs in ({"start_line": 21}, {"line_limit": 500}):
        paged = await _invoke(read_file, box, path="uploads/big.csv", **kwargs)
        assert not paged["ok"] and "uploaded file is previewed" in paged["error"]


@api
async def test_the_model_sees_the_note_on_attachment_turns_only(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api import chat as chat_api

    seen: list[tuple[list[str], str]] = []

    async def fake_run(_chat: Any, prior: Any, text: str, *_args: Any, **_kw: Any):
        seen.append(([row.content for row in prior], text))
        yield {"type": "done", "content": "ok"}

    monkeypatch.setattr(chat_api, "run_agent_response", fake_run)
    chat = await _chat(client)
    upload = (await _upload(client, chat["id"], ("a.csv", b"secret,1\n"))).json()[0]
    await _send(client, chat["id"], {"content": "sum it", "upload_ids": [upload["id"]]})
    await _send(client, chat["id"], {"content": "and again"})
    (_, first), (history, second) = seen
    assert "/workspace/uploads/a.csv (text/csv, 9 B)" in first
    assert "secret" not in first
    assert second == "and again"
    # The earlier turn is replayed with its note; the stored message is not.
    assert "/workspace/uploads/a.csv" in history[0]
    messages = (await client.get(f"/api/chat/sessions/{chat['id']}/messages")).json()
    assert messages[0]["content"] == "sum it"


# ---- view_image (#0416) -----------------------------------------------------------


class _Audit:
    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []
        self.outcomes: list[tuple[str, str | None]] = []

    async def record_start(self, **kwargs: Any) -> int:
        self.started.append(kwargs)
        return len(self.started)

    async def record_outcome(
        self, call_id: int, *, terminal_status: str, error_code: str | None = None
    ) -> None:
        self.outcomes.append((terminal_status, error_code))


async def _view(uploads: Path, **kwargs: Any) -> tuple[Any, _Audit, list[Any]]:
    from app.agent_tools import view_image

    audit = _Audit()
    outbox = Outbox()
    deps = ChatDataRuntime(
        session_factory=None,  # type: ignore[arg-type]
        settings=SimpleNamespace(),
        session_id=1,
        approvals=None,  # type: ignore[arg-type]
        outbox=outbox,
        audit=audit,  # type: ignore[arg-type]
        uploads_dir=uploads,
    )
    result = await view_image(SimpleNamespace(deps=deps, tool_call_id=None), **kwargs)
    frames = []
    while not outbox._queue.empty():
        frames.append(await outbox.get())
    return result, audit, frames


async def test_view_image_returns_the_bytes_and_audits_the_reason(
    tmp_path: Path,
) -> None:
    from pydantic_ai import BinaryContent

    (tmp_path / "receipt.png").write_bytes(PNG)
    result, audit, frames = await _view(
        tmp_path,
        path="/workspace/uploads/receipt.png",
        reason="Read the receipt total.",
    )
    text, image = result
    assert "receipt.png" in text
    assert isinstance(image, BinaryContent)
    assert image.data == PNG and image.media_type == "image/png"
    assert audit.started[0]["args"] == {
        "path": "/workspace/uploads/receipt.png",
        "reason": "Read the receipt total.",
    }
    assert audit.outcomes == [("succeeded", None)]
    # The activity trail shows the file and the reason.
    assert frames[-1]["ok"] is True
    assert frames[-1]["args"]["reason"] == "Read the receipt total."


@pytest.mark.parametrize(
    ("path", "reason", "code"),
    [
        ("/workspace/uploads/receipt.png", "  ", "no_reason"),
        ("/workspace/uploads/receipt.png", "x" * 301, "reason_too_long"),
        ("/workspace/inputs/receipt.png", "why", "not_an_upload"),
        ("/workspace/uploads/../receipt.png", "why", "not_an_upload"),
        ("/workspace/uploads/sub/receipt.png", "why", "not_an_upload"),
        ("/workspace/uploads/missing.png", "why", "missing"),
        ("/workspace/uploads/data.csv", "why", "not_an_image"),
        ("/workspace/uploads/renamed.png", "why", "not_an_image"),
    ],
)
async def test_view_image_refusals(
    tmp_path: Path, path: str, reason: str, code: str
) -> None:
    (tmp_path / "receipt.png").write_bytes(PNG)
    (tmp_path / "data.csv").write_bytes(b"a,b\n")
    (tmp_path / "renamed.png").write_bytes(b"%PDF-1.7\n")
    result, audit, _ = await _view(tmp_path, path=path, reason=reason)
    assert isinstance(result, str) and "error" in result
    assert audit.outcomes == [("failed", code)]


async def test_view_image_refuses_an_image_over_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.agent_tools as agent_tools

    monkeypatch.setattr(agent_tools, "MAX_IMAGE_BYTES", 10)
    (tmp_path / "big.png").write_bytes(PNG)
    result, audit, _ = await _view(tmp_path, path="uploads/big.png", reason="why")
    assert "cannot be shown" in result and audit.outcomes == [("failed", "too_large")]


@pytest.mark.parametrize("enabled", [True, False])
def test_view_image_is_registered_only_for_a_model_that_accepts_images(
    monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    import app.agent as agent_mod

    configure_codex(monkeypatch)
    agent = agent_mod.build_agent(tools_enabled=True, image_input_enabled=enabled)
    assert agent is not None
    assert ("view_image" in agent._function_toolset.tools) is enabled
    prompt = "\n".join(str(p) for p in agent._system_prompts)
    assert ("view_image shows you" in prompt) is enabled
    assert ("You cannot see images" in prompt) is not enabled
    assert agent_mod.no_forbidden_tools(agent)


def test_image_support_comes_from_the_model_list() -> None:
    from app import model_catalog

    found = model_catalog._catalog(
        model_catalog.parse_codex_models(
            {
                "models": [
                    {
                        "slug": "seer",
                        "visibility": "list",
                        "input_modalities": ["text", "image"],
                    },
                    {
                        "slug": "blind",
                        "visibility": "list",
                        "input_modalities": ["text"],
                    },
                    {"slug": "quiet", "visibility": "list"},
                ]
            }
        ),
        "test",
    )
    assert model_catalog.accepts_images(found, "seer")
    assert not model_catalog.accepts_images(found, "blind")
    assert not model_catalog.accepts_images(found, "quiet")
    assert not model_catalog.accepts_images(found, "unknown")


async def test_an_unreachable_model_list_means_no_images() -> None:
    from app import model_catalog

    # The suite's model list is offline (conftest), so nothing is known.
    assert await model_catalog.images_accepted("gpt-test-model") is False
    assert await model_catalog.images_accepted() is False


def test_the_fake_model_receives_the_image_in_the_tool_result(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With a function model, the tool result carries the bytes and type."""
    from pydantic_ai import Agent, BinaryContent
    from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    from app.agent_tools import view_image

    (tmp_path / "r.png").write_bytes(PNG)
    seen: list[Any] = []

    def model(messages: list[Any], info: AgentInfo) -> ModelResponse:
        returns = [
            p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)
        ]
        if not returns:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "view_image",
                        {"path": "/workspace/uploads/r.png", "reason": "Read it."},
                    )
                ]
            )
        seen.extend(returns)
        from pydantic_ai.messages import TextPart

        return ModelResponse(parts=[TextPart("done")])

    agent: Agent[ChatDataRuntime, str] = Agent(
        FunctionModel(model), deps_type=ChatDataRuntime
    )
    agent.tool(view_image)
    deps = ChatDataRuntime(
        session_factory=None,  # type: ignore[arg-type]
        settings=SimpleNamespace(),
        session_id=1,
        approvals=None,  # type: ignore[arg-type]
        outbox=Outbox(),
        audit=_Audit(),  # type: ignore[arg-type]
        uploads_dir=tmp_path,
    )
    agent.run_sync("look", deps=deps)
    images = [
        item
        for part in seen
        for item in (part.content if isinstance(part.content, list) else [part.content])
        if isinstance(item, BinaryContent)
    ]
    assert images and images[0].data == PNG and images[0].media_type == "image/png"


# ---- the QFX Import handoff (#0417) ------------------------------------------------

_QFX = (Path(__file__).resolve().parent / "fixtures" / "checking.qfx").read_bytes()


def test_no_chat_tool_can_import() -> None:
    """The agent opens the reviewed import; no tool of its commits one."""
    import inspect

    import app.agent_tools as agent_tools
    from app.agent_tools import DATA_TOOL_ALLOWLIST

    assert [n for n in DATA_TOOL_ALLOWLIST if "import" in n] == ["open_import"]
    source = inspect.getsource(agent_tools)
    assert "commit_import" not in source and "/api/import" not in source


async def _open_import(session_id: int, path: str) -> tuple[Any, _Audit, list[Any]]:
    from app.agent_tools import open_import
    from app.db import SessionFactory

    audit = _Audit()
    outbox = Outbox()
    deps = ChatDataRuntime(
        session_factory=SessionFactory,
        settings=SimpleNamespace(),
        session_id=session_id,
        approvals=None,  # type: ignore[arg-type]
        outbox=outbox,
        audit=audit,  # type: ignore[arg-type]
    )
    result = await open_import(SimpleNamespace(deps=deps, tool_call_id=None), path=path)
    frames = []
    while not outbox._queue.empty():
        frames.append(await outbox.get())
    return json.loads(result), audit, frames


@api
async def test_open_import_hands_a_statement_to_the_import_page(client: Any) -> None:
    chat, other = await _chat(client), await _chat(client)
    statement, notes = (
        await _upload(client, chat["id"], ("march.qfx", _QFX), ("notes.txt", b"hi"))
    ).json()
    result, audit, frames = await _open_import(chat["id"], statement["path"])
    assert result["opened"] == "/workspace/uploads/march.qfx"
    opened = [f for f in frames if f["type"] == "open_import"]
    assert opened == [
        {
            "type": "open_import",
            "session_id": chat["id"],
            "upload_id": statement["id"],
            "name": "march.qfx",
        }
    ]
    assert audit.outcomes == [("succeeded", None)]
    # Nothing was imported.
    assert (await client.get("/api/accounts")).json() == []

    for session_id, path in (
        (chat["id"], notes["path"]),
        (chat["id"], "/workspace/uploads/missing.qfx"),
        (other["id"], statement["path"]),
    ):
        refused, audit, frames = await _open_import(session_id, path)
        assert "error" in refused
        assert not [f for f in frames if f["type"] == "open_import"]
        assert audit.outcomes == [("failed", "not_importable")]


def test_the_note_tells_the_agent_how_to_import_a_statement() -> None:
    from app.chat_uploads import upload_note

    note = upload_note([("s.qfx", "application/x-ofx", 10), ("a.csv", "text/csv", 1)])
    lines = note.splitlines()
    assert lines[1].endswith("to import it, call open_import")
    assert "open_import" not in lines[2]


@api
async def test_a_statement_is_flagged_and_imported_by_upload_id(client: Any) -> None:
    chat, other = await _chat(client), await _chat(client)
    flagged, plain = (
        await _upload(
            client, chat["id"], ("statement.txt", _QFX), ("notes.txt", b"OFX notes\n")
        )
    ).json()
    # Detected from the content, whatever the extension.
    assert flagged["importable"] == "ofx" and flagged["import_warning"] is None
    assert plain["importable"] is None

    by_upload = {"chat_session_id": str(chat["id"]), "upload_id": str(flagged["id"])}
    preview = await client.post("/api/import/parse", data=by_upload)
    assert preview.status_code == 200, preview.text
    assert preview.json()["transaction_count"] > 0
    assert preview.json()["repeat_warning"] is None

    # Another chat's id, or a file that is not a statement, is refused.
    wrong_chat = {"chat_session_id": str(other["id"]), "upload_id": str(flagged["id"])}
    assert (await client.post("/api/import/parse", data=wrong_chat)).status_code == 404
    not_ofx = {"chat_session_id": str(chat["id"]), "upload_id": str(plain["id"])}
    assert (await client.post("/api/import/parse", data=not_ofx)).status_code == 422
    assert (await client.post("/api/import/parse", data={})).status_code == 422

    account = (
        await client.post(
            "/api/accounts", json={"name": "Checking", "kind": "checking"}
        )
    ).json()
    committed = await client.post(
        "/api/import", data={**by_upload, "account_id": str(account["id"])}
    )
    assert committed.status_code == 200, committed.text
    assert committed.json()["inserted_count"] > 0

    # The same file again: the chip and the preview both warn before commit.
    again = (await _upload(client, chat["id"], ("again.qfx", _QFX))).json()[0]
    assert "already imported into Checking" in again["import_warning"]
    repeat = await client.post(
        "/api/import/parse",
        data={"chat_session_id": str(chat["id"]), "upload_id": str(again["id"])},
    )
    assert "already imported" in repeat.json()["repeat_warning"]


@api
async def test_the_same_account_and_dates_warn_even_from_a_changed_file(
    client: Any,
) -> None:
    account = (
        await client.post("/api/accounts", json={"name": "Main", "kind": "checking"})
    ).json()
    first = await client.post(
        "/api/import",
        files={"file": ("a.qfx", _QFX, "application/qfx")},
        data={"account_id": str(account["id"])},
    )
    assert first.status_code == 200, first.text
    # Same statement, different bytes (trailing whitespace): not the same file.
    changed = _QFX + b"\n\n"
    preview = await client.post(
        "/api/import/parse", files={"file": ("b.qfx", changed, "application/qfx")}
    )
    warning = preview.json()["repeat_warning"]
    assert warning is not None and "covering" in warning and "Main" in warning


@api
async def test_an_ofx2_xml_statement_imports_from_the_chat(client: Any) -> None:
    """Plain OFX, not just QFX: the XML form imports end to end (#0417)."""
    data = (
        Path(__file__).resolve().parent / "fixtures" / "ofx2_checking.ofx"
    ).read_bytes()
    chat = await _chat(client)
    upload = (await _upload(client, chat["id"], ("statement.ofx", data))).json()[0]
    assert upload["importable"] == "ofx"
    assert upload["media_type"] == "application/x-ofx"
    by_upload = {"chat_session_id": str(chat["id"]), "upload_id": str(upload["id"])}
    preview = (await client.post("/api/import/parse", data=by_upload)).json()
    assert preview["transaction_count"] == 2 and preview["total_amount"] == "2013.52"
    account = (
        await client.post("/api/accounts", json={"name": "OFX", "kind": "checking"})
    ).json()
    committed = await client.post(
        "/api/import", data={**by_upload, "account_id": str(account["id"])}
    )
    assert committed.status_code == 200, committed.text
    assert committed.json()["inserted_count"] == 2
