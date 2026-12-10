"""The local sandbox through the real Deno host (#0399, #0401, #0402).

These spawn the pinned Deno with the backend's own command and permissions, so
they need `make sandbox-fetch` first and skip without it. The last test is the
feature's closing case: a chat turn through the API publishes rows, aggregates
them with ``decimal`` in ``run_python``, and answers from the aggregate.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import configure_codex, delete_tables
from pydantic_ai.messages import ToolReturnPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from app import clock, llm, sandbox, sandbox_hosts
from app.config import settings
from app.db import SessionFactory
from app.main import app
from app.pyvisor_client import InputFileUpload
from app.sandbox import LocalSandbox
from app.sandbox_contract import SandboxUnavailableError
from app.sandbox_inputs import new_input_filename

pytestmark = [
    pytest.mark.skipif(
        not sandbox_hosts.host_status(settings).available,
        reason="the local sandbox host is not installed (make sandbox-fetch)",
    ),
]


@pytest.fixture(autouse=True)
async def _fresh_host() -> AsyncIterator[None]:
    # A host's process belongs to the event loop that started it.
    await sandbox_hosts.shutdown()
    yield
    await sandbox_hosts.shutdown()


def _box(tmp_path: Path, name: str = "chat") -> LocalSandbox:
    return LocalSandbox(tmp_path / name, sandbox_hosts.current_host(settings))


async def _publish(box: LocalSandbox, rows: list[dict[str, Any]]) -> str:
    async def content() -> AsyncIterator[bytes]:
        for row in rows:
            yield (json.dumps(row) + "\n").encode()

    metadata = await box.publish_input(
        InputFileUpload(
            filename=new_input_filename("forecast"),
            row_count=len(rows),
            content=content(),
        )
    )
    return metadata.path


async def test_python_aggregates_a_published_input_exactly(tmp_path: Path) -> None:
    box = _box(tmp_path)
    path = await _publish(
        box, [{"amount": "0.10"}, {"amount": "0.20"}, {"amount": "-12.34"}]
    )
    code = (
        "import json\nfrom decimal import Decimal\n"
        f"rows = [json.loads(l) for l in open({path!r})]\n"
        "total = sum(Decimal(r['amount']) for r in rows)\n"
        "open('summary.json', 'w').write(json.dumps({'total': str(total)}))\n"
        "print(total)"
    )
    result = await box.run_python(code=code, script=None, args=[], timeout=30)
    assert result.status == "completed" and result.exit_code == 0, result
    assert result.stdout == "-12.04\n"
    assert json.loads((tmp_path / "chat/summary.json").read_text()) == {
        "total": "-12.04"
    }
    assert result.changed_paths == ("summary.json",)


async def test_files_persist_between_runs_and_scripts_take_arguments(
    tmp_path: Path,
) -> None:
    box = _box(tmp_path)
    await box.run_python(
        code="open('tool.py','w').write('import sys\\nprint(sys.argv[1:])')",
        script=None,
        args=[],
        timeout=30,
    )
    result = await box.run_python(
        code=None, script="/workspace/tool.py", args=["a", "b"], timeout=30
    )
    assert result.stdout == "['a', 'b']\n", result


async def test_a_job_cannot_change_published_inputs(tmp_path: Path) -> None:
    box = _box(tmp_path)
    path = await _publish(box, [{"amount": "1.00"}])
    result = await box.run_python(
        code=f"open({path!r}, 'w').write('tampered')", script=None, args=[], timeout=30
    )
    assert "discarded" in result.stderr
    on_disk = (tmp_path / "chat" / path.removeprefix("/workspace/")).read_text()
    assert on_disk == '{"amount": "1.00"}\n'


async def test_an_upload_is_read_only_at_workspace_uploads(tmp_path: Path) -> None:
    """Python sees the user's upload and cannot change it (#0413)."""
    box = _box(tmp_path)
    await box.store_upload(
        "purchases.csv",
        b"merchant,amount\nA,1.50\nA,2.25\nB,4.00\n",
        max_file_bytes=1000,
    )
    code = (
        "import csv\nfrom decimal import Decimal\n"
        "rows = list(csv.DictReader(open('/workspace/uploads/purchases.csv')))\n"
        "print(sum(Decimal(r['amount']) for r in rows if r['merchant'] == 'A'))\n"
        "open('/workspace/uploads/purchases.csv', 'w').write('tampered')"
    )
    result = await box.run_python(code=code, script=None, args=[], timeout=30)
    assert result.stdout == "3.75\n", result
    assert "uploads were discarded" in result.stderr
    assert (
        (tmp_path / "chat/uploads/purchases.csv")
        .read_bytes()
        .startswith(b"merchant,amount")
    )


async def test_a_timeout_returns_partial_output_and_the_next_job_works(
    tmp_path: Path,
) -> None:
    box = _box(tmp_path)
    result = await box.run_python(
        code="print('started', flush=True)\nwhile True: pass",
        script=None,
        args=[],
        timeout=1,
    )
    assert result.status == "timed_out" and "started" in result.stdout
    after = await box.run_python(code="print('ok')", script=None, args=[], timeout=30)
    assert after.stdout == "ok\n"


async def test_a_host_past_its_hard_deadline_is_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = _box(tmp_path)
    await box.run_python(code="1", script=None, args=[], timeout=30)
    host = box.host
    assert isinstance(host, sandbox_hosts.DenoHost)
    first = host._process
    assert first is not None
    # Deadline shorter than the harness's own grace, so the backend acts first.
    monkeypatch.setattr(sandbox_hosts, "HARD_DEADLINE_MARGIN_SECONDS", 0.5)
    with pytest.raises(SandboxUnavailableError, match="restarted"):
        await box.run_python(
            code="import js\njs.eval('for(;;){}')", script=None, args=[], timeout=1
        )
    assert first.returncode is not None
    monkeypatch.setattr(sandbox_hosts, "HARD_DEADLINE_MARGIN_SECONDS", 45.0)
    after = await box.run_python(
        code="print('fresh')", script=None, args=[], timeout=30
    )
    assert after.stdout == "fresh\n" and host._process is not first


async def test_another_chat_gets_a_fresh_interpreter(tmp_path: Path) -> None:
    one, two = _box(tmp_path, "one"), _box(tmp_path, "two")
    await one.run_python(code="1", script=None, args=[], timeout=30)
    host = one.host
    assert isinstance(host, sandbox_hosts.DenoHost)
    process = host._process
    await two.run_python(code="1", script=None, args=[], timeout=30)
    assert host._process is not process
    assert not (tmp_path / "two/summary.json").exists()


async def test_the_host_describes_itself(tmp_path: Path) -> None:
    info = json.loads((await _box(tmp_path).describe(30)).stdout)
    assert info["python"].startswith("3.14") and info["pyodide"].startswith("314.")
    assert {"numpy", "pandas"} <= set(info["packages"])
    assert info["host"] == "deno"


# ---- the closing case, through the API (#0397) -------------------------------

_HAS_DB = bool(os.environ.get("MIDINERO_DATABASE_URL"))


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    from app.db import engine

    async def clean() -> None:
        async with SessionFactory() as session:
            await delete_tables(
                session,
                (
                    "chat_tool_calls",
                    "chat_messages",
                    "chat_turns",
                    "chat_sessions",
                    "application_settings",
                    "recurring_occurrences",
                    "recurring_items",
                    "payees",
                    "ledger_entries",
                    "accounts",
                ),
            )
            await session.commit()

    await clean()
    await engine.dispose()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    await clean()
    await engine.dispose()


def _scripted_model(seen: dict[str, Any]) -> FunctionModel:
    """read_forecast, then run_python over its export, then answer from it."""

    async def stream(messages: list[Any], info: Any) -> AsyncIterator[Any]:
        returns = [
            part
            for message in messages
            for part in getattr(message, "parts", [])
            if isinstance(part, ToolReturnPart)
        ]
        seen.setdefault("tools", [t.name for t in info.function_tools])
        if not returns:
            today = clock.today()
            args = {
                "start": today.isoformat(),
                "end": (today + timedelta(days=27)).isoformat(),
                "record_types": ["transaction"],
            }
            yield {
                0: DeltaToolCall(
                    name="read_forecast", json_args=json.dumps(args), tool_call_id="c1"
                )
            }
        elif len(returns) == 1:
            exported = json.loads(returns[0].model_response_str())
            path = exported["input"]["path"]
            code = (
                "import json\nfrom decimal import Decimal\n"
                f"rows = [json.loads(line) for line in open({path!r})]\n"
                "print(json.dumps({'count': len(rows), "
                "'total': str(sum(Decimal(r['amount']) for r in rows))}))"
            )
            yield {
                0: DeltaToolCall(
                    name="run_python",
                    json_args=json.dumps({"code": code}),
                    tool_call_id="c2",
                )
            }
        else:
            result = json.loads(returns[-1].model_response_str())
            seen["run_python"] = result
            aggregate = json.loads(result["content"])
            yield (
                f"Checking: {aggregate['count']} scheduled payments totalling "
                f"{aggregate['total']}."
            )

    return FunctionModel(model_name="scripted", stream_function=stream)


@pytest.mark.integration
@pytest.mark.skipif(not _HAS_DB, reason="MIDINERO_DATABASE_URL not set")
async def test_a_chat_turn_aggregates_published_rows_in_run_python(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_codex(monkeypatch)
    seen: dict[str, Any] = {}
    model = _scripted_model(seen)
    monkeypatch.setattr(llm, "build_model", lambda *_a, **_k: model)

    account = (
        await client.post(
            "/api/accounts", json={"name": "Checking", "kind": "checking"}
        )
    ).json()
    payee = (await client.post("/api/payees", json={"name": "Synthetic gym"})).json()
    created = await client.post(
        "/api/recurring",
        json={
            "kind": "bill",
            "payee_id": payee["id"],
            "account_id": account["id"],
            "amount": "10.10",
            "frequency": "weekly",
            "next_date": clock.today().isoformat(),
        },
    )
    assert created.status_code == 201, created.text
    chosen = await client.patch(
        "/api/settings/agent-tools", json={"sandbox_backend": "pyodide"}
    )
    assert chosen.status_code == 200, chosen.text

    chat = (
        await client.post("/api/chat/sessions", json={"tools_enabled": True})
    ).json()
    frames: list[dict[str, Any]] = []
    async with client.stream(
        "POST",
        f"/api/chat/sessions/{chat['id']}/messages",
        json={"content": "What do my scheduled payments over four weeks add up to?"},
        timeout=120,
    ) as response:
        assert response.status_code == 200
        buffer = ""
        async for chunk in response.aiter_text():
            buffer += chunk
            while "\n\n" in buffer:
                frame, buffer = buffer.split("\n\n", 1)
                frames.append(json.loads(frame.removeprefix("data: ")))

    assert "run_python" in seen["tools"] and "run_bash_cmd" not in seen["tools"]
    done = next((f for f in frames if f["type"] == "done"), None)
    assert done is not None, frames
    # Four weekly 10.10 payments, summed as Decimal inside the sandbox.
    assert done["content"] == "Checking: 4 scheduled payments totalling -40.40."
    assert seen["run_python"]["ok"] is True

    uid = uuid.UUID(chat["uid"])
    folder = sandbox.session_folder(settings, uid)
    assert folder is not None and (folder / "inputs").is_dir()
    # Never the application directory: the folder sits beside this test's
    # disposable database (docs/database.md).
    assert folder.parent.name.endswith(".test-sandbox")

    deleted = await client.delete(f"/api/chat/sessions/{chat['id']}")
    assert deleted.status_code == 204
    assert not folder.exists()
    await client.patch("/api/settings/agent-tools", json={"sandbox_backend": "pyodide"})
    await asyncio.sleep(0)


# ---- every shipped package, through the agent (#0400, #0402) ----------------

#: What a model is asked to do, and the code a correct answer runs: one smoke
#: check per vendored package, then each package's version.
PACKAGE_PROMPT = (
    "Use the Python sandbox to smoke-test every package it ships: numpy, pandas, "
    "python-dateutil, pytz and six. Report each package's version."
)
PACKAGE_SMOKE = """import datetime, json
from decimal import Decimal

results = {}

import numpy as np
values = np.array([1.5, 2.5, 3.0])
assert float(values.sum()) == 7.0 and np.isclose(values.mean(), 7.0 / 3)
assert np.linalg.inv(np.array([[2.0, 0.0], [0.0, 4.0]]))[1, 1] == 0.25
results["numpy"] = np.__version__

import pandas as pd
frame = pd.DataFrame(
    {"payee": ["A", "B", "A"], "amount": [Decimal("1.10"), Decimal("2.20"), Decimal("3.30")]}
)
totals = frame.groupby("payee")["amount"].sum()
assert totals["A"] == Decimal("4.40") and totals["B"] == Decimal("2.20")
months = pd.Series(pd.to_datetime(["2026-01-05", "2026-01-20", "2026-02-03"])).dt.to_period("M")
assert months.value_counts().loc[pd.Period("2026-01")] == 2
results["pandas"] = pd.__version__

import dateutil
from dateutil import parser
from dateutil.relativedelta import relativedelta
assert parser.parse("2026-01-31") + relativedelta(months=1) == datetime.datetime(2026, 2, 28)
results["python-dateutil"] = dateutil.__version__

import pytz
summer = pytz.timezone("America/New_York").localize(datetime.datetime(2026, 7, 1, 12))
assert summer.utcoffset() == datetime.timedelta(hours=-4)
results["pytz"] = pytz.__version__

import six
assert six.PY3 and six.text_type is str
results["six"] = six.__version__

print(json.dumps(results, sort_keys=True))
"""


def _manifest_packages() -> dict[str, str]:
    manifest = json.loads(
        (Path(__file__).resolve().parents[2] / "sandbox" / "manifest.json").read_text()
    )
    return {
        name: entry["version"]
        for name, entry in manifest["pyodide"]["packages"].items()
    }


def _package_model(seen: dict[str, Any]) -> FunctionModel:
    """Run the smoke code in run_python once, then answer with its report."""

    async def stream(messages: list[Any], info: Any) -> AsyncIterator[Any]:
        returns = [
            part
            for message in messages
            for part in getattr(message, "parts", [])
            if isinstance(part, ToolReturnPart)
        ]
        if not returns:
            seen["prompt"] = " ".join(
                str(getattr(part, "content", ""))
                for message in messages
                for part in getattr(message, "parts", [])
            )
            yield {
                0: DeltaToolCall(
                    name="run_python",
                    json_args=json.dumps(
                        {"code": PACKAGE_SMOKE, "timeout_seconds": 60}
                    ),
                    tool_call_id="smoke",
                )
            }
        else:
            seen["run_python"] = json.loads(returns[-1].model_response_str())
            yield seen["run_python"]["content"] or "the smoke test failed"

    return FunctionModel(model_name="scripted", stream_function=stream)


@pytest.mark.integration
@pytest.mark.skipif(not _HAS_DB, reason="MIDINERO_DATABASE_URL not set")
async def test_the_agent_smoke_tests_every_shipped_package(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_codex(monkeypatch)
    seen: dict[str, Any] = {}
    model = _package_model(seen)
    monkeypatch.setattr(llm, "build_model", lambda *_a, **_k: model)
    chosen = await client.patch(
        "/api/settings/agent-tools", json={"sandbox_backend": "pyodide"}
    )
    assert chosen.status_code == 200, chosen.text
    chat = (
        await client.post("/api/chat/sessions", json={"tools_enabled": True})
    ).json()
    frames: list[dict[str, Any]] = []
    async with client.stream(
        "POST",
        f"/api/chat/sessions/{chat['id']}/messages",
        json={"content": PACKAGE_PROMPT},
        timeout=180,
    ) as response:
        assert response.status_code == 200
        buffer = ""
        async for chunk in response.aiter_text():
            buffer += chunk
            while "\n\n" in buffer:
                frame, buffer = buffer.split("\n\n", 1)
                frames.append(json.loads(frame.removeprefix("data: ")))

    expected = _manifest_packages()
    # The prompt names every package the manifest ships, so it cannot go stale.
    for name in expected:
        assert name in seen["prompt"], name
    result = seen["run_python"]
    assert result["ok"] is True, result
    # Every smoke assertion passed, and each package is the pinned build.
    assert json.loads(result["content"]) == expected
    done = next((f for f in frames if f["type"] == "done"), None)
    assert done is not None, frames
    assert json.loads(done["content"]) == expected
    await client.patch("/api/settings/agent-tools", json={"sandbox_backend": "pyodide"})
