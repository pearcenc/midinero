"""FastAPI application entrypoint.

Wires the domain routers under ``/api`` while keeping the foundation ``/health``
probe intact.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager, suppress

from fastapi import Depends, FastAPI
from starlette.routing import Route

from app import (
    clock,
    codex_login,
    codex_refresh,
    dbfile,
    live_updates,
    model_sources,
    runtime_settings,
    sandbox_hosts,
    schema_version,
    services,
)
from app import repositories as repo
from app.api import (
    accounts,
    backups,
    budget,
    chat,
    chat_uploads,
    forecast,
    identity,
    import_money,
    imports,
    labels,
    ledger,
    ledger_search,
    payees,
    playbooks,
    recurring,
    reports,
)
from app.api import (
    settings as settings_api,
)
from app.authz import IdentityMiddleware, enforce_read_only, read_safe
from app.config import settings
from app.db import SessionFactory, db_ok, engine, refresh_session_timezone
from app.desktop_auth import DesktopAuthMiddleware
from app.mcp_server import container_endpoint
from app.runtime_settings import RuntimeSettingsMiddleware
from app.spa import SinglePageApp
from app.sql_query import (
    close_financial_query_pool,
    database_path,
    financial_query_metrics,
    financial_query_status,
)

log = logging.getLogger(__name__)


async def _report_reporting_connection(*, sql_tool_enabled: bool) -> None:
    """Say at boot when the agent's SQL tool is on but cannot read (#0218).

    The tool is registered from the settings row, which knows nothing about the
    reporting relations, so a missing curated surface is otherwise invisible
    until somebody opens the Settings page: the model is still offered the tool,
    every call fails mid-turn, and the agent quietly routes around it. One line
    at boot, naming what was missing and never a path, is the difference between
    a weaker agent and a weaker agent somebody knows about.
    """
    if not sql_tool_enabled:
        return
    status = await financial_query_status(settings)
    if status.available:
        return
    log.warning("SQL financial queries are enabled but unavailable: %s", status.reason)


async def _catch_up_budget_only() -> None:
    async with SessionFactory() as session:
        await services.dismiss_elapsed(session, clock.today())
        await session.commit()


async def _budget_only_loop() -> None:
    """Catch local-day changes independently of read-safe requests (#0380)."""
    while True:
        await asyncio.sleep(60)
        try:
            await _catch_up_budget_only()
        except Exception:
            log.exception("Budget Only catch-up failed")


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    # One backend per file (#0426): the lock is held from startup until exit,
    # however this process was launched, and a held lock stops it here.
    database = database_path(settings)
    lock = (
        await asyncio.to_thread(dbfile.acquire, database, wait=dbfile.LOCK_WAIT_SECONDS)
        if database is not None
        else None
    )
    try:
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(_serving())
            application.state.mcp_endpoint = mcp_endpoint
            if mcp_endpoint is not None:
                await stack.enter_async_context(mcp_endpoint.run())
            updates = live_updates.LiveUpdates(engine, database)
            application.state.live_updates = updates
            task = asyncio.create_task(updates.observe())
            try:
                await updates.ready.wait()
                yield
            finally:
                updates.close()
                await task
    finally:
        if lock is not None:
            lock.release()


@asynccontextmanager
async def _serving() -> AsyncIterator[None]:
    # An acknowledged non-loopback bind is allowed and then said out loud, every
    # boot (#0307). The refused combination never reaches here — app/config.py
    # raises while the settings are built.
    bind_warning = settings.bind_warning
    if bind_warning:
        log.warning("%s", bind_warning)
    async with SessionFactory() as session:
        # First: is this the schema this build was written against? A container
        # brings the code and the migrations together, so an unmigrated database
        # would otherwise serve /health and then fail one request at a time
        # (#0214). Refusing here is loud, immediate, and says what to do.
        revision = await schema_version.require_head(session)
        log.info("database schema at %s", revision)
        # Then, and only then: create the app-wide settings file if it is
        # missing (#0425) — after the head check, so a server started on an
        # unmigrated database cannot write defaults before app.migrate copies
        # into it — adopt any retired MIDINERO_* variable once, warn about the
        # ones that are set but no longer read, and install the snapshot
        # (#0198). The pool is then re-pointed at the stored zone, which the
        # module-level engine could only guess at import.
        await runtime_settings.bootstrap(session)
        sql_tool_enabled = (
            await repo.get_application_settings(session)
        ).query_financial_data_enabled
        await repo.recover_orphaned_chat_turns(session)
        await session.commit()
    # Before anything starts a subprocess that could inherit it (#0403).
    sandbox_hosts.claim_channel(settings)
    await refresh_session_timezone()
    await _catch_up_budget_only()
    await _report_reporting_connection(sql_tool_enabled=sql_tool_enabled)
    codex_refresh.start(
        runtime_settings.current().codex_home_owned
        and model_sources.current().active == "codex"
    )
    budget_only_task = asyncio.create_task(_budget_only_loop())
    try:
        yield
    finally:
        budget_only_task.cancel()
        with suppress(asyncio.CancelledError):
            await budget_only_task
    await codex_refresh.stop()
    await codex_login.supervisor().shutdown()
    # The local sandbox's Deno host, if a turn started one (#0401).
    await sandbox_hosts.shutdown()
    await close_financial_query_pool()
    # Close the pool so SQLite can checkpoint and remove its `-wal`/`-shm`
    # sidecars. A file left behind is indistinguishable from a process that was
    # killed mid-write, and the desktop shell asserts their absence as its proof
    # that the backend was stopped rather than orphaned (#0312).
    await engine.dispose()


# Authorization (feature #0183). The app-wide dependency is what makes the
# default-deny gate impossible for a new router to opt out of: FastAPI attaches
# it to every path operation on this app, including routers included later, and
# solves it before the route's own dependencies — so a ReadOnly request to an
# undeclared route is refused with 403 before the database session is opened.
# The middleware resolves the proxy-asserted identity once per request so no
# route parses a header. See app/authz.py.
app = FastAPI(
    title="midinero",
    version="0.1.0",
    lifespan=lifespan,
    dependencies=[Depends(enforce_read_only)],
)
app.add_middleware(IdentityMiddleware, settings_provider=lambda: settings)
# Refresh the stored-settings snapshot once per request, so a change saved on
# the Settings page takes effect on the next request with no restart, while a
# request (and the chat turn it starts) keeps one consistent set of values from
# beginning to end rather than having them move underneath it.
app.add_middleware(RuntimeSettingsMiddleware)
app.add_middleware(DesktopAuthMiddleware)

app.include_router(accounts.router)
app.include_router(backups.router)
app.include_router(budget.router)
app.include_router(chat.router)
app.include_router(chat_uploads.router)
app.include_router(playbooks.router)
app.include_router(forecast.router)
app.include_router(identity.router)
app.include_router(import_money.router)
app.include_router(imports.router)
app.include_router(ledger.router)
app.include_router(ledger_search.router)
app.include_router(live_updates.router)
app.include_router(payees.router)
app.include_router(labels.router)
app.include_router(recurring.router)
app.include_router(reports.router)
app.include_router(settings_api.router)

mcp_endpoint = container_endpoint(settings)
if mcp_endpoint is not None:
    app.router.routes.append(
        Route("/mcp", mcp_endpoint, methods=["GET", "POST", "DELETE"])
    )


# Mount browser test helpers only during a test-mode boot.
if settings.test_mode:
    from app.api import test_support

    app.include_router(test_support.router)


@app.get("/health")
@read_safe
async def health() -> dict[str, object]:
    """Report service and database health."""
    db_reachable = await db_ok()
    return {
        "status": "ok",
        "db_ok": db_reachable,
        "agent_sql": financial_query_metrics(),
    }


# The built frontend, LAST and only when configured (#0212). Starlette matches
# routes in order, so this mount must come after every router or it would shadow
# them; ``app/spa.py`` keeps the API's own 404 for a reserved prefix so a client
# bug never surfaces as a page of HTML parsed as JSON. Unset
# MIDINERO_STATIC_DIR — `make dev`, pytest, the Playwright suite — installs no
# mount at all and leaves the Vite dev server serving the app.
#
# A Mount is not a path operation, so ``enforce_read_only`` does not apply to
# it. That is deliberate: a ReadOnly viewer must be able to load the app, and
# the bundle is inert. See app/authz.py § The static mount.
if settings.static_dir:
    app.mount(
        "/",
        SinglePageApp(directory=settings.static_dir),
        name="frontend",
    )
