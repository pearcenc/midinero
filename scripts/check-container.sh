#!/usr/bin/env bash
# Exercise the production entrypoint with a disposable SQLite file.
set -euo pipefail

image="${1:?usage: check-container.sh <image-ref>}"
docker run --rm --read-only --tmpfs /tmp -e MIDINERO_BIND_BEYOND_LOOPBACK=1 --entrypoint python "$image" \
  -c 'import app.main; print("app.main imported OK")'
docker run --rm --read-only --tmpfs /tmp --entrypoint python "$image" -c \
  'import certifi, os, ssl; defaults = ssl.get_default_verify_paths(); locked = ssl.create_default_context(cafile=certifi.where()); effective = ssl.create_default_context(); assert defaults.cafile == certifi.where(), (defaults, certifi.where()); assert defaults.capath == "/app/.empty-ca-directory", defaults; assert not os.listdir(defaults.capath), defaults.capath; assert effective.cert_store_stats() == locked.cert_store_stats(), (effective.cert_store_stats(), locked.cert_store_stats()); print("Python default CA store matches certifi only")'
docker run --rm --read-only --entrypoint sh "$image" -ec '
  for notice in /app/LICENSE /app/licenses/THIRD-PARTY.txt \
    /app/licenses/codex/LICENSE /app/licenses/codex/NOTICE /app/licenses/codex/Ratatui-LICENSE \
    /app/licenses/pyodide/LICENSE /app/licenses/pyodide/CPython-LICENSE /app/licenses/deno/LICENSE; do
    test -s "$notice"
  done
'
docker run --rm --read-only --tmpfs /tmp --entrypoint codex "$image" --version
# The local sandbox's Deno host, spawned exactly as the backend spawns it, runs
# Python and cannot reach the network or the environment (#0401).
docker run --rm -i --read-only --tmpfs /tmp -e MIDINERO_BIND_BEYOND_LOOPBACK=1 --entrypoint python "$image" - <<'PY'
import asyncio
import json
import tempfile
from pathlib import Path

from app import sandbox_hosts
from app.config import Settings
from app.sandbox import LocalSandbox

PROBE = """
import js, json
from decimal import Decimal
import numpy, pandas
results = {"sum": str(Decimal("0.1") + Decimal("0.2"))}
for name, attempt in {
    "fetch": lambda: js.fetch("https://example.com/"),
    "env": lambda: js.Deno.env.get("HOME"),
    "read": lambda: js.Deno.readTextFileSync("/etc/hostname"),
    "write": lambda: js.Deno.writeTextFileSync("/tmp/escape", "x"),
    "run": lambda: js.Deno.Command.new("/bin/sh").outputSync(),
}.items():
    try:
        value = attempt()
        if hasattr(value, "then"):
            await value
        results[name] = "ALLOWED"
    except BaseException as exc:
        results[name] = "refused"
print(json.dumps(results))
"""


async def main() -> None:
    settings = Settings()
    status = sandbox_hosts.host_status(settings)
    assert status.available and status.kind == "deno", status
    box = LocalSandbox(Path(tempfile.mkdtemp()) / "chat", sandbox_hosts.current_host(settings))
    result = await box.run_python(code=PROBE, script=None, args=[], timeout=60)
    await sandbox_hosts.shutdown()
    assert result.exit_code == 0, result
    probe = json.loads(result.stdout)
    assert probe == {"sum": "0.3", "fetch": "refused", "env": "refused", "read": "refused", "write": "refused", "run": "refused"}, probe
    print("Pyodide sandbox runs Python under Deno with every probe refused")


asyncio.run(main())
PY

container_id="$(docker run -d --read-only --tmpfs /tmp \
  --tmpfs /data:uid=10001,gid=10001,mode=0700 \
  -e MIDINERO_BIND_BEYOND_LOOPBACK=1 \
  -e MIDINERO_DATABASE_URL=sqlite+aiosqlite:////data/container.test.db \
  -e MIDINERO_SETTINGS_FILE=/data/settings.test.json \
  -e MIDINERO_IDENTITY_ANONYMOUS_ROLE=ReadOnly \
  -e MIDINERO_IDENTITY_ROLES=synthetic-admin=Admin \
  "$image")"
cleanup() {
  docker rm -f "$container_id" >/dev/null
}
trap cleanup EXIT

for attempt in {1..60}; do
  status="$(docker inspect --format '{{.State.Health.Status}}' "$container_id")"
  if [ "$status" = healthy ]; then
    # The app-wide settings file was created beside the database (#0425).
    docker exec "$container_id" test -f /data/settings.test.json
    docker exec "$container_id" python -c \
      'import urllib.request; response = urllib.request.urlopen("http://127.0.0.1:8000/"); assert response.status == 200; assert b"<html" in response.read().lower(); assert urllib.request.urlopen("http://127.0.0.1:8000/api/chat/sessions").status == 200'
    # The agent's authorizer depends on the image's SQLite, not the test
    # runner's, so every curated relation is read through it here (#0396).
    docker exec -i "$container_id" python - <<'PY'
import asyncio
import sqlite3

from app import reporting, sql_query
from app.config import Settings

QUERIES = [f"SELECT * FROM {view.name} LIMIT 1" for view in reporting.CURATED_VIEWS]
QUERIES.append(
    "SELECT recurring_item_id, payee, label_name, recurring_kind,"
    " money(signed_amount_cents) AS amount, frequency_label, to_account_id,"
    " budget_only FROM agent_reporting_recurring_items WHERE active = 1"
    " ORDER BY label_name, payee"
)


async def main() -> None:
    settings = Settings()
    failures = []
    for query in QUERIES:
        try:
            await sql_query.execute_financial_query(settings, query)
        except sql_query.FinancialQueryError as exc:
            failures.append(f"{query}: {exc}")
    await sql_query.close_financial_query_pool()
    assert not failures, "\n".join(failures)
    print(f"SQLite {sqlite3.sqlite_version}: {len(QUERIES)} reporting queries authorized")


asyncio.run(main())
PY
    docker exec -i "$container_id" python - <<'PY'
import asyncio
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def main() -> None:
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", trust_env=False) as settings:
        path = "/api/settings/mcp/token"
        body = {"generation": None}
        headers = {"X-Midinero-Settings": "1"}
        assert (await settings.get("/api/settings/mcp")).json() == {
            "available": True, "configured": False, "generation": None,
        }
        assert (await settings.post(path, json=body, headers=headers)).status_code == 403
        assert (await settings.get("/mcp")).status_code == 401
        issued = await settings.post(
            path, json=body, headers={**headers, "X-Tailscale-User-LoginName": "synthetic-admin"}
        )
        assert issued.status_code == 200
        assert issued.headers["Cache-Control"] == "no-store"
        token = issued.json()["token"]
    async with (
        httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, trust_env=False) as http,
        streamable_http_client("http://127.0.0.1:8000/mcp", http_client=http) as (read, write, _),
        ClientSession(read, write) as mcp,
    ):
        assert (await mcp.initialize()).protocolVersion == "2025-11-25"
        assert "list_accounts" in {tool.name for tool in (await mcp.list_tools()).tools}
        assert not (await mcp.call_tool("list_accounts")).isError
    print("MCP Streamable HTTP initialized, listed tools and called list_accounts")


asyncio.run(main())
PY
    echo 'OK: migrations, API health, reporting surface, built SPA and MCP on a disposable database'
    exit 0
  fi
  if [ "$(docker inspect --format '{{.State.Running}}' "$container_id")" != true ]; then
    break
  fi
  sleep 2
done
docker logs "$container_id" >&2
echo 'Container failed its runtime check.' >&2
exit 1
