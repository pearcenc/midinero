"""DB-enabled tests for the settings store, the System tab, and Memories.

Feature #0197 (stories #0198–#0203). Runs against ``MIDINERO_DATABASE_URL`` (the
test DB) like the other integration suites.

What is worth checking here rather than in the unit suite is everything that
only exists once a real row and a real request are involved: the migration's
columns and their defaults, a change taking effect without a restart, the
one-shot adoption of a retired environment variable, the two date bases still
agreeing after the zone moves, and the API refusing to serve a secret.
"""

from __future__ import annotations

import datetime
import os
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from conftest import delete_tables
from sqlalchemy import select, text

import app.config as config_module
from app import clock, runtime_settings, settings_file
from app import repositories as repo
from app.db import SessionFactory
from app.main import app
from app.models import ApplicationSettings, ChatSession, Memory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("MIDINERO_DATABASE_URL"),
        reason="MIDINERO_DATABASE_URL not set",
    ),
]

READ_ONLY = {"X-Tailscale-User-LoginName": "guest@example.com"}
ADMIN = {"X-Tailscale-User-LoginName": "boss@example.com"}


@pytest.fixture(autouse=True)
async def _clean_db(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.db import engine

    # A developer's real .env would otherwise decide whether "a retired variable
    # is still set" is true, which is not something a test may depend on.
    monkeypatch.setattr(
        runtime_settings, "_REPO_ROOT_ENV", Path(clock.__file__) / "nonexistent"
    )
    for setting in runtime_settings.STORED_SETTINGS:
        monkeypatch.delenv(setting.env_var, raising=False)
    monkeypatch.setattr(config_module.settings, "identity_roles", "")
    async with SessionFactory() as session:
        await delete_tables(
            session,
            ("memories", "chat_messages", "chat_sessions", "application_settings"),
        )
        await session.commit()
    await engine.dispose()
    yield
    async with SessionFactory() as session:
        await session.execute(text("DELETE FROM application_settings"))
        await session.commit()
    await engine.dispose()


@pytest.fixture
async def client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _by_name(payload: dict) -> dict[str, dict]:
    return {row["name"]: row for row in payload["settings"]}


# ---- the read/write contract (#0198) ---------------------------------------


async def test_the_read_contract_publishes_values_defaults_and_bounds(client) -> None:
    resp = await client.get("/api/settings/application")
    assert resp.status_code == 200, resp.text
    rows = _by_name(resp.json())

    # Every registered setting is served, and none has been invented client-side.
    assert set(rows) == {s.name for s in runtime_settings.STORED_SETTINGS}

    zone = rows["local_timezone"]
    assert zone["value"] == "America/New_York"
    assert zone["default"] == "America/New_York"
    assert zone["kind"] == "timezone"
    assert zone["group"] == "general"
    assert zone["write_gated"] is True
    assert rows["codex_home_owned"]["value"] is False
    assert rows["codex_home_owned"]["write_gated"] is True

    heartbeat = rows["chat_sse_heartbeat_seconds"]
    assert heartbeat["value"] == "15"
    assert heartbeat["units"] == "seconds"
    assert heartbeat["minimum"] == "0"
    assert heartbeat["exclusive_minimum"] is True

    chat = rows["chat_model"]
    assert chat["allow_empty"] is True
    assert chat["empty_means"] == "Use the default model"


async def test_a_change_takes_effect_with_no_restart(client) -> None:
    """The point of the whole story: the next use sees the new value."""
    resp = await client.patch(
        "/api/settings/application", json={"chat_model": "fast/Answering-Model"}
    )
    assert resp.status_code == 200, resp.text
    assert _by_name(resp.json())["chat_model"]["value"] == "fast/Answering-Model"

    # The process-wide snapshot every caller reads has moved, without a reboot.
    assert runtime_settings.current().chat_model == "fast/Answering-Model"

    # And it is durable: a fresh read of the app-wide settings file agrees.
    settings_file.clear_cache()
    assert settings_file.values()["chat_model"] == "fast/Answering-Model"


async def test_a_rejected_write_names_the_field_and_changes_nothing(client) -> None:
    before = _by_name((await client.get("/api/settings/application")).json())

    resp = await client.patch(
        "/api/settings/application",
        json={"chat_model": "good/Model", "local_timezone": "Mars/Olympus_Mons"},
    )
    assert resp.status_code == 422, resp.text
    assert "local_timezone" in resp.json()["detail"]

    after = _by_name((await client.get("/api/settings/application")).json())
    # Not even the valid half of the payload landed.
    assert after["chat_model"]["value"] == before["chat_model"]["value"]
    assert after["local_timezone"]["value"] == before["local_timezone"]["value"]


async def test_an_unknown_setting_is_refused_rather_than_stored(client) -> None:
    resp = await client.patch(
        "/api/settings/application", json={"deepinfra_api_key": "sk-nope"}
    )
    assert resp.status_code == 422
    assert "deepinfra_api_key" in resp.json()["detail"]


# ---- the access split (#0198/#0199) ----------------------------------------


async def test_desktop_access_preferences_are_durable_and_admin_only(
    client, monkeypatch
):
    from app.api import settings as settings_api

    monkeypatch.setattr(settings_api, "_desktop_client", lambda _: True)
    rows = _by_name((await client.get("/api/settings/application")).json())
    assert rows["desktop_token_required"]["value"] is True
    assert rows["desktop_port"]["value"] == 0
    monkeypatch.setattr(
        config_module.settings, "identity_roles", "guest@example.com=ReadOnly"
    )
    for updates in ({"desktop_token_required": False}, {"desktop_port": 8123}):
        response = await client.patch(
            "/api/settings/application", json=updates, headers=READ_ONLY
        )
        assert response.status_code == 403
    for port in (-1, 65536, "not-a-port", 8123.5):
        assert (
            await client.patch("/api/settings/application", json={"desktop_port": port})
        ).status_code == 422
    response = await client.patch(
        "/api/settings/application",
        json={"desktop_token_required": False, "desktop_port": 8123},
    )
    assert response.status_code == 200
    runtime_settings.reset()
    rows = _by_name((await client.get("/api/settings/application")).json())
    assert rows["desktop_token_required"]["value"] is False
    assert rows["desktop_port"]["value"] == 8123


async def test_web_clients_cannot_edit_desktop_preferences_even_with_electron_user_agent(
    client,
):
    headers = {"User-Agent": "Mozilla/5.0 Electron/44.2.0"}
    rows = _by_name(
        (await client.get("/api/settings/application", headers=headers)).json()
    )
    for name in ("desktop_port", "desktop_token_required"):
        assert rows[name]["editable"] is False
        assert (
            rows[name]["disabled_reason"]
            == "Available only in the Electron desktop app."
        )
    for updates in ({"desktop_token_required": False}, {"desktop_port": 8123}):
        response = await client.patch(
            "/api/settings/application", json=updates, headers=headers
        )
        assert response.status_code == 403


async def test_readonly_may_turn_operational_settings(client, monkeypatch) -> None:
    monkeypatch.setattr(
        config_module.settings, "identity_roles", "guest@example.com=ReadOnly"
    )
    resp = await client.patch(
        "/api/settings/application",
        json={"web_search_live": True},
        headers=READ_ONLY,
    )
    assert resp.status_code == 200, resp.text
    assert _by_name(resp.json())["web_search_live"]["value"] is True


async def test_readonly_may_not_change_the_date_basis(client, monkeypatch) -> None:
    """It moves overdue days, forecast first days and snapshot ages."""
    monkeypatch.setattr(
        config_module.settings, "identity_roles", "guest@example.com=ReadOnly"
    )
    resp = await client.patch(
        "/api/settings/application",
        json={"local_timezone": "Europe/Lisbon"},
        headers=READ_ONLY,
    )
    assert resp.status_code == 403
    assert "local_timezone" in resp.json()["detail"]

    read = await client.get("/api/settings/application", headers=READ_ONLY)
    rows = _by_name(read.json())
    assert rows["local_timezone"]["value"] == "America/New_York"
    # The read contract tells the client which controls it may render.
    assert rows["local_timezone"]["editable"] is False
    assert rows["chat_model"]["editable"] is True


async def test_only_admin_selects_the_owned_codex_home(client, monkeypatch) -> None:
    monkeypatch.setattr(
        config_module.settings,
        "identity_roles",
        "guest@example.com=ReadOnly,boss@example.com=Admin",
    )
    refused = await client.patch(
        "/api/settings/application",
        json={"codex_home_owned": True},
        headers=READ_ONLY,
    )
    assert refused.status_code == 403
    read = await client.get("/api/settings/application", headers=READ_ONLY)
    assert _by_name(read.json())["codex_home_owned"]["editable"] is False

    enabled = await client.patch(
        "/api/settings/application",
        json={"codex_home_owned": True},
        headers=ADMIN,
    )
    assert enabled.status_code == 200
    assert runtime_settings.current().codex_home_owned is True
    assert settings_file.values()["codex_home_owned"] is True


# ---- the one-shot adoption of a retired variable (#0198) -------------------


async def test_the_first_boot_adopts_a_customized_variable(
    monkeypatch, caplog: pytest.LogCaptureFixture
) -> None:
    """An app-wide variable is adopted into the file, once; the per-file
    timezone is warned about, never adopted (#0425)."""
    monkeypatch.setenv("MIDINERO_LOCAL_TIMEZONE", "Europe/Lisbon")
    monkeypatch.setenv("MIDINERO_CHAT_MODEL_RETRIES", "3")
    with caplog.at_level("WARNING", logger="app.runtime_settings"):
        async with SessionFactory() as session:
            snapshot = await runtime_settings.bootstrap(session)
    assert snapshot.local_timezone == runtime_settings.DEFAULTS.local_timezone
    assert snapshot.chat_model_retries == 3
    assert "MIDINERO_LOCAL_TIMEZONE" in caplog.text

    stored = settings_file.values()
    assert stored["chat_model_retries"] == 3
    assert stored["env_settings_adopted_at"] is not None
    async with SessionFactory() as session:
        row = await repo.get_application_settings(session)
        assert row.local_timezone == runtime_settings.DEFAULTS.local_timezone


async def test_an_unset_variable_leaves_the_built_in_default() -> None:
    async with SessionFactory() as session:
        snapshot = await runtime_settings.bootstrap(session)
    assert snapshot.local_timezone == runtime_settings.DEFAULTS.local_timezone


async def test_a_second_boot_changes_nothing(monkeypatch) -> None:
    monkeypatch.setenv("MIDINERO_CHAT_MODEL", "env/Model")
    async with SessionFactory() as session:
        await runtime_settings.bootstrap(session)
    stamped = settings_file.values()["env_settings_adopted_at"]
    async with SessionFactory() as session:
        again = await runtime_settings.bootstrap(session)
    assert again.chat_model == "env/Model"
    assert settings_file.values()["env_settings_adopted_at"] == stamped


async def test_a_value_changed_through_the_api_survives_a_later_boot(
    client, monkeypatch
) -> None:
    """The adoption must never resurrect itself over a deliberate change."""
    monkeypatch.setenv("MIDINERO_CHAT_MODEL", "env/Model")
    async with SessionFactory() as session:
        await runtime_settings.bootstrap(session)

    resp = await client.patch(
        "/api/settings/application", json={"chat_model": "chosen/Model"}
    )
    assert resp.status_code == 200, resp.text

    async with SessionFactory() as session:
        after_reboot = await runtime_settings.bootstrap(session)
    assert after_reboot.chat_model == "chosen/Model"


async def test_a_stale_variable_is_reported_not_obeyed(
    monkeypatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("MIDINERO_CHAT_MODEL", "stale/Model")
    async with SessionFactory() as session:
        await runtime_settings.bootstrap(session)
    settings_file.update({"chat_model": "chosen/Model"})

    with caplog.at_level("WARNING", logger="app.runtime_settings"):
        async with SessionFactory() as session:
            snapshot = await runtime_settings.bootstrap(session)

    assert snapshot.chat_model == "chosen/Model"
    warning = "\n".join(record.getMessage() for record in caplog.records)
    assert "MIDINERO_CHAT_MODEL" in warning
    assert "chosen/Model" in warning  # the stored value that is in effect
    assert "stale/Model" in warning  # the ignored environment value


async def test_an_invalid_retired_variable_warns_and_does_not_stop_the_boot(
    monkeypatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("MIDINERO_LOCAL_TIMEZONE", "Mars/Olympus_Mons")
    with caplog.at_level("WARNING", logger="app.runtime_settings"):
        async with SessionFactory() as session:
            snapshot = await runtime_settings.bootstrap(session)
    assert snapshot.local_timezone == runtime_settings.DEFAULTS.local_timezone
    assert "MIDINERO_LOCAL_TIMEZONE" in "\n".join(
        record.getMessage() for record in caplog.records
    )


# ---- the two date bases still agree (#0199) --------------------------------


def _zone_whose_local_date_differs_from_utc() -> str:
    """A real zone that is on a different calendar day than UTC right now.

    This is the #0190 condition itself, not a matching string: whatever the hour
    the suite runs at, one of these two extremes is on the other side of
    midnight from UTC.
    """
    utc_today = datetime.datetime.now(datetime.UTC).date()
    for name in ("Pacific/Kiritimati", "Pacific/Midway"):
        if datetime.datetime.now(ZoneInfo(name)).date() != utc_today:
            return name
    raise AssertionError("no zone differs from UTC's date, which cannot happen")


async def test_python_and_sql_answer_today_the_same_after_the_zone_changes(
    client,
) -> None:
    zone = _zone_whose_local_date_differs_from_utc()
    resp = await client.patch(
        "/api/settings/application", json={"local_timezone": zone}
    )
    assert resp.status_code == 200, resp.text

    async with SessionFactory() as session:
        row = (
            await session.execute(
                text("SELECT local_today() AS local_today, date('now') AS utc_today")
            )
        ).one()

    assert clock.timezone_name() == zone
    # The two bases agree...
    assert row.local_today == clock.today().isoformat()
    # ...on a day that is *not* UTC's, which is exactly when #0190 bit.
    assert row.local_today != row.utc_today


async def test_local_today_follows_a_zone_change_with_no_ddl(client) -> None:
    """No settings save runs DDL, so the answer must not be baked in anywhere.

    On PostgreSQL `local_today()` was a `SECURITY DEFINER` function that read
    `application_settings.local_timezone` itself. Here it is a per-connection
    Python function over :mod:`app.clock` (#0304), so the test is the same
    property from the outside: change the zone, and SQL's answer moves with
    Python's on a connection that was already open.
    """
    async with SessionFactory() as session:
        for zone in ("UTC", _zone_whose_local_date_differs_from_utc()):
            resp = await client.patch(
                "/api/settings/application", json={"local_timezone": zone}
            )
            assert resp.status_code == 200, resp.text
            answer = (
                await session.execute(text("SELECT local_today() AS today"))
            ).scalar_one()
            assert answer == clock.today().isoformat()


# ---- the read-only System tab (#0202) --------------------------------------


async def test_the_system_tab_serves_no_secret_and_masks_a_credential(
    client,
) -> None:
    resp = await client.get("/api/settings/system")
    assert resp.status_code == 200, resp.text
    body = resp.json()

    rows = {row["name"]: row for row in body["settings"]}
    # No provider key is configured in the app any more (#0329).
    assert "tavily_api_key" not in rows
    # The Codex credential is reported by mode only (#0326).
    assert "codex_credential" in rows
    assert "deepinfra_api_key" not in rows
    # There is one connection and it is served masked, never with a password.
    # The agent's second DSN is gone entirely (#0304).
    assert "agent_database_url" not in rows
    assert "secret" not in rows["database_url"]["value"]
    # Every stored setting is listed alongside the environment-only ones.
    for setting in runtime_settings.STORED_SETTINGS:
        assert setting.name in rows
    assert all(
        not row["editable"] for row in body["settings"] if row["source"] != "stored"
    )


async def test_the_system_tab_is_identical_for_both_roles(client, monkeypatch) -> None:
    monkeypatch.setattr(
        config_module.settings,
        "identity_roles",
        "guest@example.com=ReadOnly, boss@example.com=Admin",
    )
    readonly = await client.get("/api/settings/system", headers=READ_ONLY)
    admin = await client.get("/api/settings/system", headers=ADMIN)
    assert readonly.status_code == 200
    assert admin.status_code == 200
    assert readonly.json() == admin.json()


async def test_the_system_tab_reads_the_live_configuration(client) -> None:
    """Not a value captured at boot: a change is visible on the next visit."""
    await client.patch("/api/settings/application", json={"chat_model": "just/Changed"})
    resp = await client.get("/api/settings/system")
    rows = {row["name"]: row for row in resp.json()["settings"]}
    assert rows["chat_model"]["value"] == "just/Changed"
    assert rows["chat_model"]["source"] == "stored"


async def test_the_system_tab_shows_a_retired_variable_as_ignored(
    client, monkeypatch
) -> None:
    async with SessionFactory() as session:
        await runtime_settings.bootstrap(session)
    monkeypatch.setenv("MIDINERO_WEB_SEARCH_MAX_USES", "7")
    resp = await client.get("/api/settings/system")
    row = {r["name"]: r for r in resp.json()["settings"]}["web_search_max_uses"]
    assert row["ignored_env_value"] == "7"
    # The stored value that is actually in effect, rendered with its units.
    assert row["value"] == "3 searches"


async def test_the_derived_answers_are_present(client) -> None:
    resp = await client.get("/api/settings/system")
    names = {fact["name"] for fact in resp.json()["derived"]}
    assert names == {"reporting_connection", "financial_query", "compute_sandbox"}


# ---- the read-only Memories tab (#0203) ------------------------------------


async def _add_memory(
    session,
    content: str,
    *,
    created_at: datetime.datetime,
    archived: bool = False,
    origin_session_id: int | None = None,
    kind: str = "fact",
    importance: int = 0,
) -> Memory:
    memory = Memory(
        content=content,
        kind=kind,
        importance=importance,
        archived=archived,
        created_at=created_at,
        origin_session_id=origin_session_id,
    )
    session.add(memory)
    await session.flush()
    return memory


async def test_memories_are_newest_first_and_exclude_archived(client) -> None:
    base = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    async with SessionFactory() as session:
        await _add_memory(session, "older", created_at=base)
        await _add_memory(
            session, "newer", created_at=base + datetime.timedelta(days=1)
        )
        await _add_memory(session, "archived", created_at=base, archived=True)
        await session.commit()

    body = (await client.get("/api/settings/memories")).json()
    assert [item["content"] for item in body["items"]] == ["newer", "older"]
    # Archived memories are already soft-deleted and do not affect recall, so
    # listing them would misrepresent what is steering the agent's answers.
    assert body["total"] == 2


async def test_a_memory_serves_only_what_the_tab_shows(client) -> None:
    async with SessionFactory() as session:
        await _add_memory(
            session,
            "prefers weekly summaries",
            created_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
            kind="preference",
            importance=3,
        )
        await session.commit()

    resp = await client.get("/api/settings/memories")
    item = resp.json()["items"][0]
    assert set(item) == {
        "id",
        "content",
        "kind",
        "importance",
        "created_at",
        "origin_session_id",
        "origin_session_title",
    }
    assert item["kind"] == "preference"
    assert item["importance"] == 3


async def test_a_memory_links_its_origin_session_when_one_remains(client) -> None:
    async with SessionFactory() as session:
        chat = ChatSession(title="Grocery budget")
        session.add(chat)
        await session.flush()
        await _add_memory(
            session,
            "from a conversation",
            created_at=datetime.datetime(2026, 1, 2, tzinfo=datetime.UTC),
            origin_session_id=chat.id,
        )
        await _add_memory(
            session,
            "orphaned",
            created_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
        )
        await session.commit()
        chat_id = chat.id

    items = (await client.get("/api/settings/memories")).json()["items"]
    assert items[0]["origin_session_id"] == chat_id
    assert items[0]["origin_session_title"] == "Grocery budget"
    # A memory that was never attributed renders without a link, not broken.
    assert items[1]["origin_session_id"] is None
    assert items[1]["origin_session_title"] is None


async def test_a_memory_whose_origin_session_was_deleted_still_renders(client) -> None:
    async with SessionFactory() as session:
        chat = ChatSession(title="Deleted later")
        session.add(chat)
        await session.flush()
        await _add_memory(
            session,
            "survives its session",
            created_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
            origin_session_id=chat.id,
        )
        await session.commit()
        await session.delete(chat)
        await session.commit()

    items = (await client.get("/api/settings/memories")).json()["items"]
    assert items[0]["content"] == "survives its session"
    assert items[0]["origin_session_id"] is None


async def test_the_list_is_bounded_and_pages(client) -> None:
    base = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    async with SessionFactory() as session:
        for index in range(5):
            await _add_memory(
                session,
                f"memory {index}",
                created_at=base + datetime.timedelta(days=index),
            )
        await session.commit()

    first = (await client.get("/api/settings/memories?limit=2")).json()
    assert [item["content"] for item in first["items"]] == ["memory 4", "memory 3"]
    assert first["total"] == 5

    second = (await client.get("/api/settings/memories?limit=2&offset=2")).json()
    assert [item["content"] for item in second["items"]] == ["memory 2", "memory 1"]

    # An unbounded request is refused rather than served.
    assert (await client.get("/api/settings/memories?limit=100000")).status_code == 422


async def test_an_empty_store_reports_an_explicit_empty(client) -> None:
    body = (await client.get("/api/settings/memories")).json()
    assert body == {"items": [], "total": 0, "limit": 50, "offset": 0}


async def test_the_memory_endpoint_is_readable_by_both_roles(
    client, monkeypatch
) -> None:
    monkeypatch.setattr(
        config_module.settings,
        "identity_roles",
        "guest@example.com=ReadOnly, boss@example.com=Admin",
    )
    for headers in (READ_ONLY, ADMIN):
        assert (
            await client.get("/api/settings/memories", headers=headers)
        ).status_code == 200


async def test_no_write_route_exists_for_memories(client) -> None:
    """Curation is deliberately a later story; this one opens no door to it."""
    memory_routes = [
        route
        for route in app.routes
        if getattr(route, "path", "").startswith("/api/settings/memories")
    ]
    methods: set[str] = set()
    for route in memory_routes:
        methods |= set(getattr(route, "methods", set()))
    assert methods <= {"GET", "HEAD"}


# ---- the migration's own columns -------------------------------------------


async def test_the_migration_defaults_match_the_built_in_defaults() -> None:
    """A row created with no values and a new settings file are the defaults."""
    async with SessionFactory() as session:
        await session.execute(text("INSERT INTO application_settings (id) VALUES (1)"))
        await session.commit()
        row = (
            await session.execute(
                select(ApplicationSettings).where(ApplicationSettings.id == 1)
            )
        ).scalar_one()
        snapshot = runtime_settings.snapshot(row, settings_file.values())
    assert snapshot == runtime_settings.DEFAULTS
    assert settings_file.values()["env_settings_adopted_at"] is None


async def test_the_provider_key_routes_are_gone(client) -> None:
    """Tavily was the only provider; with it gone, so is the keys panel (#0329)."""
    assert (await client.get("/api/settings/keys")).status_code in {404, 405}
    put = await client.put("/api/settings/keys/tavily", json={"key": "x"})
    assert put.status_code in {404, 405}


# ---- the model list and its validation (#0330) ------------------------------


def _fake_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import model_catalog  # noqa: PLC0415

    listed = model_catalog._catalog(
        [
            model_catalog.ModelOption(
                "gpt-a", "GPT-A", efforts=("low", "high"), default_effort="low"
            ),
            model_catalog.ModelOption("gpt-b", "GPT-B"),
        ],
        "fake list",
    )

    async def fetch(provider, *, home, transport=None):
        return listed

    monkeypatch.setattr(model_catalog, "fetch", fetch)


async def test_the_model_list_serves_no_secret(
    client, codex_configured, monkeypatch
) -> None:
    from conftest import CODEX_TEST_KEY  # noqa: PLC0415

    from app import llm  # noqa: PLC0415

    _fake_catalog(monkeypatch)
    response = await client.get("/api/settings/models", headers=READ_ONLY)
    assert response.status_code == 200
    body = response.json()
    assert body["available"] is True
    # Each empty setting names what it sends: the built-in default on openai.
    chat = llm.BUILT_IN_ROUTES["chat"]
    assert body["defaults"]["chat_model"] == chat.model
    assert body["defaults"]["chat_reasoning_effort"] == chat.reasoning_effort
    assert [m["id"] for m in body["models"]] == ["gpt-a", "gpt-b"]
    assert body["models"][0]["efforts"] == ["low", "high"]
    assert CODEX_TEST_KEY not in response.text
    assert "authorization" not in response.text.casefold()
    assert "account" not in response.text.casefold()


async def test_the_model_list_says_why_it_is_unavailable(client) -> None:
    body = (await client.get("/api/settings/models")).json()
    assert body["available"] is False
    assert "no Codex profile" in body["problem"]
    assert body["models"] == []
    assert body["fallback_efforts"] == ["minimal", "low", "medium", "high", "xhigh"]


async def test_a_model_the_provider_does_not_serve_is_refused(
    client, codex_configured, monkeypatch
) -> None:
    _fake_catalog(monkeypatch)
    refused = await client.patch(
        "/api/settings/application", json={"chat_model": "gpt-x"}
    )
    assert refused.status_code == 422
    assert "not offered by this provider" in refused.json()["detail"]
    stored = await client.patch(
        "/api/settings/application", json={"chat_model": "gpt-b"}
    )
    assert stored.status_code == 200
    assert _by_name(stored.json())["chat_model"]["value"] == "gpt-b"


async def test_with_no_list_any_model_is_saved(client, codex_configured) -> None:
    # The conftest's offline transport makes the fetch fail: no list.
    response = await client.patch(
        "/api/settings/application", json={"chat_model": "gpt-anything"}
    )
    assert response.status_code == 200


async def test_an_effort_is_checked_against_its_route_model(
    client, codex_configured, monkeypatch
) -> None:
    _fake_catalog(monkeypatch)
    refused = await client.patch(
        "/api/settings/application",
        json={"chat_model": "gpt-a", "chat_reasoning_effort": "xhigh"},
    )
    assert refused.status_code == 422
    assert refused.json()["detail"].startswith("chat_reasoning_effort")
    stored = await client.patch(
        "/api/settings/application",
        json={"chat_model": "gpt-a", "chat_reasoning_effort": "high"},
    )
    assert stored.status_code == 200
    assert runtime_settings.current().chat_reasoning_effort == "high"


async def test_the_amount_mask_is_not_a_stored_setting(client):
    """The mask is in-memory UI state (#0424): not served, and not writable."""
    listed = await client.get("/api/settings/application")
    assert "mask_amounts" not in _by_name(listed.json())
    refused = await client.patch(
        "/api/settings/application", json={"mask_amounts": True}
    )
    assert refused.status_code == 422


async def test_help_dismissals_are_independent_durable_and_operational(
    client, monkeypatch
):
    import asyncio

    from app.models import Account

    monkeypatch.setattr(
        config_module.settings, "identity_roles", "guest@example.com=ReadOnly"
    )
    async with SessionFactory.begin() as session:
        await repo.get_application_settings(session)
        session.add(
            Account(
                name="Synthetic guidance account",
                kind="checking",
                opening_balance=Decimal("123.45"),
            )
        )
    async with SessionFactory() as session:
        before = (await session.execute(text("SELECT * FROM accounts"))).all()
    assert (await client.get("/api/settings/help")).json() == {"dismissed": []}
    response = await client.post("/api/settings/help/bills/dismiss", headers=READ_ONLY)
    assert response.status_code == 200
    assert response.json() == {"dismissed": ["bills"]}
    responses = await asyncio.gather(
        client.post("/api/settings/help/forecast/dismiss", headers=READ_ONLY),
        client.post("/api/settings/help/skip/dismiss", headers=READ_ONLY),
    )
    assert all(response.status_code == 200 for response in responses)
    assert (await client.get("/api/settings/help")).json() == {
        "dismissed": ["bills", "forecast", "skip"]
    }
    assert (await client.post("/api/settings/help/unknown/dismiss")).status_code == 422
    assert settings_file.values()["help_dismissals"] == {
        "bills": True,
        "forecast": True,
        "skip": True,
    }
    async with SessionFactory() as session:
        assert (await session.execute(text("SELECT * FROM accounts"))).all() == before


# ---- two homes (#0425) -------------------------------------------------------


async def test_each_field_is_written_to_its_own_home(client) -> None:
    resp = await client.patch(
        "/api/settings/application",
        json={"local_timezone": "Asia/Tokyo", "chat_model": "file/Model"},
    )
    assert resp.status_code == 200, resp.text
    rows = _by_name(resp.json())
    assert rows["local_timezone"]["scope"] == "file"
    assert rows["chat_model"]["scope"] == "app"
    assert "local_timezone" not in settings_file.path().read_text()
    assert settings_file.values()["chat_model"] == "file/Model"
    async with SessionFactory() as session:
        row = await repo.get_application_settings(session)
        assert row.local_timezone == "Asia/Tokyo"


async def test_a_failed_file_write_leaves_the_row_unchanged(
    client, monkeypatch
) -> None:
    def fail(_changes):
        raise OSError("synthetic disk full")

    monkeypatch.setattr(settings_file, "update", fail)
    with pytest.raises(OSError, match="synthetic disk full"):
        await client.patch(
            "/api/settings/application",
            json={"local_timezone": "Asia/Tokyo", "chat_model": "file/Model"},
        )
    with pytest.raises(OSError, match="synthetic disk full"):
        await client.patch(
            "/api/settings/agent-tools",
            json={"query_financial_data_enabled": False, "sandbox_backend": "pyodide"},
        )
    async with SessionFactory() as session:
        row = await repo.get_application_settings(session)
        assert row.local_timezone == runtime_settings.DEFAULTS.local_timezone
        assert row.query_financial_data_enabled is True


async def test_agent_tools_writes_both_homes(client) -> None:
    resp = await client.patch(
        "/api/settings/agent-tools",
        json={"query_financial_data_enabled": False, "sandbox_backend": "pyodide"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["query_financial_data_enabled"] is False
    assert resp.json()["sandbox_backend"] == "pyodide"
    assert settings_file.values()["sandbox_backend"] == "pyodide"
    async with SessionFactory() as session:
        row = await repo.get_application_settings(session)
        assert row.query_financial_data_enabled is False
