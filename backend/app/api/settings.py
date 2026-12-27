"""Single-user application settings: the agent-tool toggles, the runtime-editable
settings row, the read-only configuration diagnostics, and the memory store.

One Settings router (feature #0197), with these surfaces:

* ``/agent-tools`` — the model-invocable data capabilities: the SQL toggle and
  the one sandbox backend (#0398).
* ``/application`` — **one** endpoint reads the runtime-editable settings and
  **one** writes them. Every value is validated server-side by
  :mod:`app.runtime_settings`, and a rejected write changes nothing.
* ``/help`` — independent durable workflow-help dismissals (#0349).
* ``/grid-layouts`` — each data grid's saved column layout, kept in the open
  database file (#0437). Presentation only, so both roles may use it.
* ``/system`` — every non-secret setting, read live, with its effective value and
  where that value came from. Read-only for every role, and no secret is served
  under any role (#0202).
* ``/memories`` — the agent's remembered memories, read-only and paged (#0203).
* ``/models`` — the models the active provider serves, for the model and effort
  selects; never a credential (#0330).
* ``/codex/*`` — owned-home sign-in and status, Admin-only (#0355).
* ``/chat-mcp`` — outbound chat MCP connections and approved tool selections, Admin-only.
* ``/providers`` and ``/provider-selection`` — midinero-managed endpoint metadata,
  active choice and write-only tokens, Admin-only (#0358–#0360).

**Two homes (#0425).** ``local_timezone`` and ``query_financial_data_enabled``
are on the open database's ``application_settings`` row; every other value is
in the app-wide settings file (:mod:`app.settings_file`). Each endpoint keeps
its shape and reads and writes each field in its own home.

**Access.** These follow the existing rule rather than inventing one. Stored
settings are operational state, so the endpoints are ``@read_safe`` like the
agent-tool toggles and a ReadOnly viewer may turn most values. Writing
``local_timezone`` changes reported financial dates; selecting
``codex_home_owned`` changes the credential used for model calls. Desktop token
and port preferences control local access. These are gated on ``canWrite``
(``write_gated`` in the registry) and refused for a ReadOnly requester with the
same 403 the app-wide gate uses.
"""

from __future__ import annotations

import asyncio
import secrets
import uuid
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Final, Literal

from fastapi import (
    APIRouter,
    Body,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

import app.repositories as repo
from app import (
    chat_mcp,
    codex_login,
    codex_profile,
    codex_refresh,
    config_diagnostics,
    db,
    grid_layouts,
    llm,
    model_catalog,
    model_sources,
    runtime_settings,
    sandbox,
    settings_file,
)
from app.authz import READ_ONLY_REFUSAL, read_safe, request_identity
from app.codex_profile import ResolvedProvider
from app.config import settings
from app.db import get_session
from app.mcp_server import McpEndpoint, container_available, token_verifier
from app.models import ApplicationSettings, GridLayout, McpAccess
from app.schemas import (
    AgentToolSettingsOut,
    AgentToolSettingsUpdate,
    ApplicationSettingsOut,
    ApplicationSettingsUpdate,
    CodexLoginOut,
    CodexStatusOut,
    DerivedFactOut,
    MemoryOut,
    MemoryPageOut,
    ModelCatalogOut,
    ModelOptionOut,
    SandboxBackendOut,
    SettingDescriptorOut,
    SettingReportOut,
    SystemConfigurationOut,
)
from app.sql_query import FinancialQueryStatus, financial_query_status

router = APIRouter(prefix="/api/settings", tags=["settings"])
_codex_login_lock = asyncio.Lock()
SessionDep = Annotated[AsyncSession, Depends(get_session)]
#: The fallback when the resolver could not say anything more specific. The
#: specific reason is what a reader needs (#0218): "never configured" and
#: "configured and refused because it reached a different database" are
#: different problems, and a single static sentence hid both.
_SQL_UNAVAILABLE = (
    "Separate read-only database access is unavailable; configure or restore "
    "the reporting connection."
)


def _unavailable_reason(sql_status: FinancialQueryStatus) -> str | None:
    if sql_status.available:
        return None
    return sql_status.reason or _SQL_UNAVAILABLE


#: The Memories tab pages rather than loading an unbounded store in one request.
MEMORY_PAGE_DEFAULT = 50
MEMORY_PAGE_MAX = 200


def _out(
    row: ApplicationSettings, sql_status: FinancialQueryStatus
) -> AgentToolSettingsOut:
    """The per-file SQL toggle and the app-wide sandbox choice (#0425)."""
    backends = sandbox.availability(settings)
    chosen = settings_file.values()["sandbox_backend"]
    return AgentToolSettingsOut(
        query_financial_data_enabled=row.query_financial_data_enabled,
        query_financial_data_available=sql_status.available,
        query_financial_data_unavailable_reason=_unavailable_reason(sql_status),
        sandbox_backend=chosen,
        sandbox_backend_effective=sandbox.effective_backend(chosen, settings),
        sandbox_backends=[
            SandboxBackendOut(
                backend=item.backend,
                available=item.available,
                unavailable_reason=item.reason,
                host=item.host,
            )
            for item in backends.values()
        ],
    )


@router.get("/agent-tools", response_model=AgentToolSettingsOut)
@read_safe
async def get_agent_tool_settings(session: SessionDep) -> AgentToolSettingsOut:
    row = await repo.get_application_settings(session)
    return _out(row, await financial_query_status(settings))


# Read-safe by declaration (#0185): the agent-tool settings row is operational
# state, not a financial record or a scheduled bill/deposit, so a ReadOnly user
# may still configure which tools their own agent session gets.
@router.patch("/agent-tools", response_model=AgentToolSettingsOut)
@read_safe
async def update_agent_tool_settings(
    body: AgentToolSettingsUpdate, session: SessionDep
) -> AgentToolSettingsOut:
    updates = body.model_dump(exclude_unset=True)
    # Unavailable SQL can never be enabled, but disabling remains possible.
    sql_status = await financial_query_status(settings)
    if updates.get("query_financial_data_enabled") and not sql_status.available:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_unavailable_reason(sql_status) or _SQL_UNAVAILABLE,
        )
    # One sandbox at a time, and never none (#0419). Pyodide can always be
    # chosen — a missing host is a configuration error, not a refusal — and an
    # unconfigured Pyvisor never can.
    choice = updates.get("sandbox_backend")
    if choice == "pyvisor":
        status_of = sandbox.availability(settings)[choice]
        if not status_of.available:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=status_of.reason or f"The {choice} sandbox is unavailable.",
            )
    # Two homes, all or nothing: both values are validated above, the row is
    # written but not committed, then the file; a failed file write rolls the
    # row back with the request's session.
    per_file = {k: v for k, v in updates.items() if k == "query_financial_data_enabled"}
    row = await repo.update_application_settings(session, per_file)
    if "sandbox_backend" in updates:
        settings_file.update({"sandbox_backend": updates["sandbox_backend"]})
    await session.commit()
    await session.refresh(row)
    return _out(row, sql_status)


# ---- the runtime-editable settings (#0198/#0199/#0200/#0201) ----------------


def _wire(setting: runtime_settings.StoredSetting, value: object) -> bool | int | str:
    """Render one value for the wire, keeping exactness where it matters.

    A price and a duration are ``NUMERIC`` in the row, and both go out as
    strings: JSON has one number type and it is a binary float, which is exactly
    how an exact ``0.27`` becomes a cost report nobody can reconcile.
    """
    if setting.kind == "boolean":
        return bool(value)
    if setting.kind == "integer":
        return int(str(value))
    if setting.kind in {"decimal", "seconds"}:
        # ``format(..., "f")`` because ``normalize()`` alone turns 120 into
        # "1.2E+2", which is the same number and an unreadable control.
        return format(Decimal(str(value)).normalize(), "f")
    return str(value)


DESKTOP_SETTINGS = frozenset({"desktop_port", "desktop_token_required"})
DESKTOP_ONLY_REASON = "Available only in the Electron desktop app."


def _desktop_client(request: Request) -> bool:
    return bool(getattr(request.state, "desktop_client", False))


def _descriptors(
    snapshot: runtime_settings.RuntimeSettings, *, can_write: bool, desktop_client: bool
) -> ApplicationSettingsOut:
    return ApplicationSettingsOut(
        settings=[
            SettingDescriptorOut(
                name=s.name,
                label=s.label,
                group=s.group,  # type: ignore[arg-type]
                kind=s.kind,  # type: ignore[arg-type]
                value=_wire(s, getattr(snapshot, s.name)),
                default=_wire(s, s.default),
                help=s.help,
                scope="file" if s.per_file else "app",
                units=s.units,
                minimum=None if s.minimum is None else str(s.minimum),
                maximum=None if s.maximum is None else str(s.maximum),
                exclusive_minimum=s.exclusive_minimum,
                allow_empty=s.allow_empty,
                empty_means=s.empty_means,
                editable=(can_write or not s.write_gated)
                and (s.name not in DESKTOP_SETTINGS or desktop_client),
                disabled_reason=DESKTOP_ONLY_REASON
                if s.name in DESKTOP_SETTINGS and not desktop_client
                else None,
                write_gated=s.write_gated,
            )
            for s in runtime_settings.STORED_SETTINGS
        ]
    )


HelpTopic = Literal["bills", "forecast", "skip"]


class HelpPreferencesOut(BaseModel):
    dismissed: list[HelpTopic]


def _help_preferences(dismissals: dict[str, bool]) -> HelpPreferencesOut:
    topics: tuple[HelpTopic, ...] = ("bills", "forecast", "skip")
    return HelpPreferencesOut(
        dismissed=[t for t in topics if dismissals.get(t) is True]
    )


@router.get("/help", response_model=HelpPreferencesOut)
@read_safe
async def get_help_preferences() -> HelpPreferencesOut:
    """App-wide: the screens are learned once, not once per file (#0425)."""
    return _help_preferences(settings_file.values()["help_dismissals"])


@router.post("/help/{topic}/dismiss", response_model=HelpPreferencesOut)
@read_safe
async def dismiss_help(topic: HelpTopic) -> HelpPreferencesOut:
    # Merged into the file on disk, so other topics' dismissals are kept.
    dismissals = settings_file.values()["help_dismissals"]
    stored = settings_file.update({"help_dismissals": {**dismissals, topic: True}})
    return _help_preferences(stored["help_dismissals"])


# ---- saved grid layouts (#0437) ----------------------------------------------


class GridLayoutOut(BaseModel):
    order: list[str]
    hidden: list[str]
    widths: dict[str, int]
    updated_at: datetime


class GridLayoutsOut(BaseModel):
    layouts: dict[str, GridLayoutOut]


def _layout_out(row: GridLayout) -> GridLayoutOut:
    return GridLayoutOut.model_validate({**row.layout, "updated_at": row.updated_at})


# Per file, not in the settings file: each set of books keeps its own layouts
# (docs/architecture.md § Configuration). Read-safe: a layout changes only what
# is drawn, never a financial record.
@router.get("/grid-layouts", response_model=GridLayoutsOut)
@read_safe
async def list_grid_layouts(session: SessionDep) -> GridLayoutsOut:
    rows = await repo.list_grid_layouts(session)
    return GridLayoutsOut(
        layouts={grid_id: _layout_out(row) for grid_id, row in rows.items()}
    )


@router.put("/grid-layouts/{grid_id}", response_model=GridLayoutOut)
@read_safe
async def put_grid_layout(
    grid_id: grid_layouts.GridId,
    session: SessionDep,
    layout: Annotated[dict[str, object], Body()],
) -> GridLayoutOut:
    try:
        row = await repo.put_grid_layout(session, grid_id, layout)
    except grid_layouts.GridLayoutError as err:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(err)
        ) from err
    await session.commit()
    await session.refresh(row)
    return _layout_out(row)


@router.delete("/grid-layouts/{grid_id}", status_code=status.HTTP_204_NO_CONTENT)
@read_safe
async def reset_grid_layout(
    grid_id: grid_layouts.GridId, session: SessionDep
) -> Response:
    await repo.delete_grid_layout(session, grid_id)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---- container MCP access (#0481) -------------------------------------------


class McpStatusOut(BaseModel):
    available: bool
    configured: bool
    generation: uuid.UUID | None


class McpTokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    generation: uuid.UUID | None


class McpTokenOut(McpStatusOut):
    token: str = Field(repr=False)


def _mcp_status(access: McpAccess | None, *, available: bool = True) -> McpStatusOut:
    return McpStatusOut(
        available=available,
        configured=access is not None,
        generation=access.generation if access is not None else None,
    )


@router.get("/mcp", response_model=McpStatusOut)
@read_safe
async def get_mcp_status(response: Response, session: SessionDep) -> McpStatusOut:
    response.headers["Cache-Control"] = "no-store"
    if not container_available(settings):
        return _mcp_status(None, available=False)
    return _mcp_status(await repo.get_mcp_access(session))


async def _require_mcp_settings(request: Request) -> None:
    if not container_available(settings):
        raise HTTPException(status_code=404, detail="Container MCP is unavailable.")
    # Require a non-safelisted browser header, including for otherwise valid JSON.
    if request.headers.get("X-Midinero-Settings") != "1":
        raise HTTPException(
            status_code=403, detail="Use Midinero Settings to change MCP access."
        )


@router.post(
    "/mcp/token",
    response_model=McpTokenOut,
    dependencies=[Depends(_require_mcp_settings)],
)
async def issue_mcp_token(
    body: McpTokenRequest, request: Request, session: SessionDep, response: Response
) -> McpTokenOut:
    token = secrets.token_urlsafe(32)
    generation = uuid.uuid4()
    if not await repo.update_mcp_access(
        session,
        expected=body.generation,
        generation=generation,
        verifier=token_verifier(token),
    ):
        raise HTTPException(
            status_code=409,
            detail="MCP settings changed. Review the current settings and try again.",
        )
    await session.commit()
    endpoint: McpEndpoint | None = getattr(request.app.state, "mcp_endpoint", None)
    if endpoint is not None:
        await endpoint.retire_generation(body.generation)
    response.headers["Cache-Control"] = "no-store"
    return McpTokenOut(
        available=True, configured=True, generation=generation, token=token
    )


@router.get("/application", response_model=ApplicationSettingsOut)
@read_safe
async def get_application_settings(
    request: Request, session: SessionDep
) -> ApplicationSettingsOut:
    """Read every runtime-editable setting with its bounds, default, and value."""
    snapshot = await runtime_settings.load(session)
    return _descriptors(
        snapshot,
        can_write=request_identity(request).can_write,
        desktop_client=_desktop_client(request),
    )


@router.patch("/application", response_model=ApplicationSettingsOut)
@read_safe
async def update_application_settings(
    body: ApplicationSettingsUpdate, request: Request, session: SessionDep
) -> ApplicationSettingsOut:
    """Write a partial settings update, all-or-nothing.

    Validation happens before anything is applied, so a payload with one bad
    field stores none of its good ones — a client never has to work out which
    half of its write landed.
    """
    can_write = request_identity(request).can_write
    try:
        updates = runtime_settings.coerce_updates(dict(body.root))
    except runtime_settings.SettingsValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"{exc.field} {exc.message}",
        ) from exc

    await _check_models(updates)

    gated = sorted(
        name
        for name in updates
        if runtime_settings.SETTINGS_BY_NAME[name].write_gated and not can_write
    )
    if gated:
        # Financial settings, credential selection and desktop access require
        # the same write capability as the app-wide gate.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"{READ_ONLY_REFUSAL} ({', '.join(gated)})",
        )

    if DESKTOP_SETTINGS.intersection(updates) and not _desktop_client(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=DESKTOP_ONLY_REASON
        )

    async with _codex_login_lock:
        if updates.get("codex_home_owned") is False:
            supervisor = codex_login.supervisor()
            if supervisor.progress().state == "pending":
                await supervisor.cancel()
            await codex_refresh.stop()
        # Each value to its own home (#0425): the row is written but not
        # committed until the file write has succeeded.
        per_file = {
            name: value
            for name, value in updates.items()
            if runtime_settings.SETTINGS_BY_NAME[name].per_file
        }
        app_wide = {k: v for k, v in updates.items() if k not in per_file}
        row = await repo.update_application_settings(session, per_file)
        stored = settings_file.update(app_wide) if app_wide else settings_file.values()
        await session.commit()
        await session.refresh(row)
    snapshot = runtime_settings.snapshot(row, stored)
    runtime_settings.install(snapshot)
    if "codex_home_owned" in updates:
        model_catalog.clear_cache()
        codex_refresh.start(
            snapshot.codex_home_owned and model_sources.current().active == "codex"
        )
    # The zone a connection was opened with cannot be changed on that
    # connection, so the pool is re-pointed here rather than at the next use.
    if "local_timezone" in updates:
        await db.refresh_session_timezone()
    return _descriptors(
        snapshot, can_write=can_write, desktop_client=_desktop_client(request)
    )


def _require_owned_home() -> None:
    if (
        not runtime_settings.current().codex_home_owned
        or model_sources.current().active != "codex"
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Select the midinero-owned Codex profile as the active source first",
        )


def _codex_status() -> CodexStatusOut:
    progress = codex_login.supervisor().progress()
    resolution = codex_profile.load()
    provider = resolution.provider
    mode = provider.auth_mode if provider else "none"
    refresh = codex_refresh.refresher().last
    if progress.state == "pending":
        state: codex_login.LoginState = "pending"
    elif provider is not None and provider.auth_mode != "none":
        state = "signed_in"
    elif progress.state == "failed":
        state = "failed"
    else:
        state = "signed_out"
    reason = progress.reason if state == "failed" else None
    if state == "signed_out" and resolution.problem and "expired" in resolution.problem:
        reason = "The sign-in expired and could not be refreshed; sign in again."
    elif refresh is not None and refresh.outcome == "failed":
        reason = f"The last token refresh failed: {refresh.reason}"
    return CodexStatusOut(
        state=state,
        mode=mode,
        reason=reason,
        code_expires_at=progress.expires_at if state == "pending" else None,
    )


@router.get("/codex/status", response_model=CodexStatusOut)
async def get_codex_status() -> CodexStatusOut:
    """Status contains neither the device code nor an account identity."""
    _require_owned_home()
    return _codex_status()


@router.post("/codex/login", response_model=CodexLoginOut)
async def start_codex_login(response: Response) -> CodexLoginOut:
    async with _codex_login_lock:
        _require_owned_home()
        await codex_refresh.stop()
        try:
            code = await codex_login.supervisor().start()
        except codex_login.LoginBusy as exc:
            codex_refresh.start(True)
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except codex_login.LoginUnavailable as exc:
            codex_refresh.start(True)
            raise HTTPException(status_code=503, detail=str(exc)) from exc
    response.headers["Cache-Control"] = "no-store"
    return CodexLoginOut(
        verification_url=code.verification_url,
        user_code=code.user_code,
        expires_at=code.expires_at,
    )


@router.delete("/codex/login", response_model=CodexStatusOut)
async def cancel_codex_login() -> CodexStatusOut:
    async with _codex_login_lock:
        _require_owned_home()
        try:
            await codex_login.supervisor().cancel()
        except codex_login.LoginUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return _codex_status()


async def _check_models(updates: dict[str, object]) -> None:
    """Refuse a model the provider does not serve, or an effort it rejects.

    Only when the list was fetched: with no list, the save goes through (#0330).
    """
    touched = set(model_catalog.MODEL_SETTINGS) | set(
        model_catalog.MODEL_SETTINGS.values()
    )
    if model_sources.current().active != "codex":
        return
    if not touched & set(updates):
        return
    catalog = await model_catalog.catalog()
    after = runtime_settings.current()
    defaults = _route_defaults(llm.resolve().provider)
    effective = {
        name: str(updates.get(name, getattr(after, name))) or (defaults[name] or "")
        for name in model_catalog.MODEL_SETTINGS
    }
    refused = model_catalog.validate_updates(catalog, updates, effective)
    if refused is not None:
        name, message = refused
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"{name} {message}",
        )


def _route_defaults(provider: ResolvedProvider | None) -> dict[str, str | None]:
    """What each empty model and effort setting sends (#0330)."""
    defaults: dict[str, str | None] = {}
    for role, (model_setting, effort_setting) in _ROUTE_SETTINGS.items():
        route = llm.default_route(role, provider)
        defaults[model_setting] = route.model or None
        defaults[effort_setting] = route.reasoning_effort
    return defaults


_ROUTE_SETTINGS: Final[dict[llm.Role, tuple[str, str]]] = {
    "chat": ("chat_model", "chat_reasoning_effort"),
}


@router.get("/models", response_model=ModelCatalogOut)
@read_safe
async def list_models() -> ModelCatalogOut:
    """The models the Codex provider serves, for the model and effort selects.

    Built on the same profile resolution as every model call. The response
    carries model ids and labels only, never the credential or account id.
    """
    catalog = await model_catalog.catalog()
    provider = llm.resolve().provider
    return ModelCatalogOut(
        available=catalog.available,
        source_kind=(
            "codex" if model_sources.current().active == "codex" else "custom"
        ),
        problem=catalog.problem,
        source=catalog.source,
        defaults=_route_defaults(provider),
        fallback_efforts=list(model_catalog.FALLBACK_EFFORTS),
        models=[
            ModelOptionOut(
                id=m.id,
                display_name=m.display_name,
                description=m.description,
                efforts=list(m.efforts),
                default_effort=m.default_effort,
            )
            for m in catalog.models
        ],
    )


# ---- read-only configuration diagnostics (#0202) ----------------------------


@router.get("/system", response_model=SystemConfigurationOut)
@read_safe
async def get_system_configuration(session: SessionDep) -> SystemConfigurationOut:
    """Every non-secret setting, read live, with its source.

    Read-only for every role, and it renders no control that writes. It is
    visible to a ReadOnly viewer, whose trust boundary is the tailnet, and no
    secret depends on that choice because none is served.
    """
    snapshot = await runtime_settings.load(session)
    sql_status = await financial_query_status(settings)
    reports = [
        *config_diagnostics.stored_reports(snapshot),
        *config_diagnostics.environment_reports(settings),
    ]
    facts = config_diagnostics.derived_facts(
        settings,
        financial_query_available=sql_status.available,
        financial_query_unavailable_reason=_unavailable_reason(sql_status),
        sandbox_backend=settings_file.values()["sandbox_backend"],
    )
    return SystemConfigurationOut(
        settings=[SettingReportOut(**asdict(r)) for r in reports],
        derived=[DerivedFactOut(**asdict(f)) for f in facts],
    )


# ---- the agent's memories, read-only (#0203) --------------------------------


@router.get("/memories", response_model=MemoryPageOut)
@read_safe
async def list_memories(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=MEMORY_PAGE_MAX)] = MEMORY_PAGE_DEFAULT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> MemoryPageOut:
    """One bounded page of remembered memories, newest first.

    Archived memories are excluded: they are already soft-deleted and do not
    affect recall, so listing them would misrepresent what is steering answers.
    The response is read-only by construction — there is no companion write
    endpoint, and curation is deliberately a later story.
    """
    rows = await repo.list_memories_page(session, limit=limit, offset=offset)
    total = await repo.count_visible_memories(session)
    return MemoryPageOut(
        items=[
            MemoryOut(
                id=memory.id,
                content=memory.content,
                kind=memory.kind,
                importance=memory.importance,
                created_at=memory.created_at,
                origin_session_id=memory.origin_session_id,
                origin_session_title=title,
            )
            for memory, title in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


class EndpointInput(BaseModel):
    """Public endpoint metadata only; credentials have a separate route."""

    model_config = ConfigDict(extra="forbid")
    name: str
    base_url: str
    wire_api: model_sources.WireApi
    models: dict[str, str] = {}
    efforts: dict[str, str] = {}


class SourceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str


def _endpoint_input(
    endpoint_id: str, body: EndpointInput, existing: dict[str, model_sources.Endpoint]
) -> model_sources.Endpoint:
    name = body.name.strip()
    if not name or len(name) > 80 or any(ord(c) < 32 for c in name):
        raise HTTPException(422, "endpoint name is invalid")
    if any(
        item.name.casefold() == name.casefold() and key != endpoint_id
        for key, item in existing.items()
    ):
        raise HTTPException(422, "endpoint name is already in use")
    try:
        url = model_sources.validate_url(body.base_url)
        models = model_sources.validate_routes(body.models)
        efforts = model_sources.validate_routes(body.efforts)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return model_sources.Endpoint(
        id=endpoint_id,
        name=name,
        base_url=url,
        wire_api=body.wire_api,
        models=models,
        efforts=efforts,
    )


async def _parse_endpoint_input(request: Request) -> EndpointInput:
    """Validate metadata without reflecting malformed input in an API error."""
    try:
        raw = await request.json()
        return EndpointInput.model_validate(raw)
    except (ValueError, ValidationError) as exc:
        raise HTTPException(422, "model endpoint request is invalid") from exc


async def _check_endpoint_models(endpoint: model_sources.Endpoint) -> None:
    """Validate against /models when a token and a usable list exist."""
    token = model_sources.read_token(endpoint.id)
    if token is None:
        return
    provider = ResolvedProvider(
        provider_id=f"midinero:{endpoint.id}",
        provider_name=endpoint.name,
        auth_mode="api_key",
        base_url=endpoint.base_url,
        wire_api=endpoint.wire_api,
        model=endpoint.models.get("chat"),
        reasoning_effort=endpoint.efforts.get("chat"),
        credential=token,
    )
    catalog = await model_catalog.fetch(provider, home=Path())
    if not catalog.available:
        return
    for role, model in endpoint.models.items():
        if model and model not in catalog.by_id:
            raise HTTPException(422, f"{role} model is not offered by this endpoint")
        effort = endpoint.efforts.get(role)
        offered = catalog.by_id.get(model)
        if (
            effort
            and offered is not None
            and offered.efforts
            and effort not in offered.efforts
        ):
            raise HTTPException(422, f"{role} effort is not offered for this model")


def _sources_out() -> dict[str, object]:
    state = model_sources.current()
    return {
        "active_source": state.active,
        "endpoints": [
            {
                "id": endpoint.id,
                "name": endpoint.name,
                "base_url": endpoint.base_url,
                "wire_api": endpoint.wire_api,
                "models": endpoint.models,
                "efforts": endpoint.efforts,
                "token_configured": model_sources.has_token(endpoint.id),
            }
            for endpoint in state.endpoints.values()
        ],
    }


def _save_sources(
    *, active: str, endpoints: dict[str, model_sources.Endpoint]
) -> dict[str, object]:
    """Write endpoint metadata and the selection to the settings file (#0425)."""
    stored = settings_file.update(
        {
            "active_model_source": active,
            "custom_model_sources": model_sources.encoded(endpoints),
        }
    )
    model_sources.install(SimpleNamespace(**stored))
    model_catalog.clear_cache()
    return _sources_out()


@router.get("/chat-mcp")
async def list_chat_mcp_services() -> list[chat_mcp.Service]:
    return chat_mcp.SERVICES.validate_python(
        settings_file.values()["chat_mcp_services"]
    )


def _save_chat_mcp_services(services: list[chat_mcp.Service]) -> None:
    try:
        settings_file.update(
            {"chat_mcp_services": [service.model_dump() for service in services]}
        )
    except runtime_settings.SettingsValidationError:
        raise HTTPException(
            422, "Invalid MCP services configuration (maximum 12 services)."
        ) from None


@router.post("/chat-mcp/discover")
async def discover_chat_mcp_tools(body: chat_mcp.ServiceInput) -> list[str]:
    try:
        async with asyncio.timeout(15), chat_mcp.connect(body) as session:
            tools = await chat_mcp.catalog(session)
    except Exception:  # noqa: BLE001
        raise HTTPException(
            502, "Could not connect to the MCP service and list its tools."
        ) from None
    return sorted({tool.name for tool in tools})


@router.post("/chat-mcp", status_code=201)
async def create_chat_mcp_service(body: chat_mcp.ServiceInput) -> chat_mcp.Service:
    service = chat_mcp.Service(id=uuid.uuid4().hex[:12], **body.model_dump())
    _save_chat_mcp_services([*await list_chat_mcp_services(), service])
    return service


@router.put("/chat-mcp/{service_id}")
async def update_chat_mcp_service(
    service_id: str, body: chat_mcp.ServiceInput
) -> chat_mcp.Service:
    services = await list_chat_mcp_services()
    if not any(item.id == service_id for item in services):
        raise HTTPException(404, "MCP service not found")
    service = chat_mcp.Service(
        id=service_id, revision=uuid.uuid4().hex, **body.model_dump()
    )
    _save_chat_mcp_services(
        [service if item.id == service_id else item for item in services]
    )
    return service


@router.delete("/chat-mcp/{service_id}", status_code=204)
async def delete_chat_mcp_service(service_id: str) -> Response:
    services = await list_chat_mcp_services()
    remaining = [item for item in services if item.id != service_id]
    if len(remaining) == len(services):
        raise HTTPException(404, "MCP service not found")
    _save_chat_mcp_services(remaining)
    return Response(status_code=204)


@router.get("/providers")
async def list_providers() -> dict[str, object]:
    """Admin-only metadata and credential presence, never token values."""
    return _sources_out()


@router.post("/providers", status_code=201)
async def create_provider(request: Request) -> dict[str, object]:
    state = model_sources.current()
    endpoint_id = uuid.uuid4().hex
    body = await _parse_endpoint_input(request)
    endpoint = _endpoint_input(endpoint_id, body, state.endpoints)
    endpoints = {**state.endpoints, endpoint_id: endpoint}
    _save_sources(active=state.active, endpoints=endpoints)
    return {"id": endpoint_id, "token_configured": False}


@router.put("/providers/{endpoint_id}")
async def update_provider(endpoint_id: str, request: Request) -> dict[str, object]:
    state = model_sources.current()
    if endpoint_id not in state.endpoints:
        raise HTTPException(404, "model endpoint not found")
    body = await _parse_endpoint_input(request)
    endpoint = _endpoint_input(endpoint_id, body, state.endpoints)
    old = state.endpoints[endpoint_id]
    if endpoint.base_url != old.base_url and model_sources.has_token(endpoint_id):
        raise HTTPException(409, "remove the endpoint token before changing its URL")
    await _check_endpoint_models(endpoint)
    return _save_sources(
        active=state.active,
        endpoints={**state.endpoints, endpoint_id: endpoint},
    )


@router.delete("/providers/{endpoint_id}")
async def remove_provider(endpoint_id: str) -> dict[str, object]:
    state = model_sources.current()
    if endpoint_id not in state.endpoints:
        raise HTTPException(404, "model endpoint not found")
    endpoints = {
        key: value for key, value in state.endpoints.items() if key != endpoint_id
    }
    active = "codex" if state.active == endpoint_id else state.active
    with model_sources.retiring_token(endpoint_id):
        result = _save_sources(active=active, endpoints=endpoints)
    if active == "codex" and runtime_settings.current().codex_home_owned:
        codex_refresh.start(True)
    return result


@router.put("/providers/{endpoint_id}/token")
async def replace_provider_token(endpoint_id: str, request: Request) -> dict[str, bool]:
    if endpoint_id not in model_sources.current().endpoints:
        raise HTTPException(404, "model endpoint not found")
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(422, "token request is invalid") from exc
    if (
        not isinstance(body, dict)
        or set(body) != {"token"}
        or not isinstance(body["token"], str)
    ):
        raise HTTPException(422, "token request is invalid")
    try:
        model_sources.write_token(endpoint_id, body["token"])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    model_catalog.clear_cache()
    return {"token_configured": True}


@router.delete("/providers/{endpoint_id}/token")
async def clear_provider_token(endpoint_id: str) -> dict[str, bool]:
    if endpoint_id not in model_sources.current().endpoints:
        raise HTTPException(404, "model endpoint not found")
    model_sources.delete_token(endpoint_id)
    model_catalog.clear_cache()
    return {"token_configured": False}


@router.put("/provider-selection")
async def select_provider(body: SourceInput) -> dict[str, object]:
    async with _codex_login_lock:
        state = model_sources.current()
        if body.source != "codex" and body.source not in state.endpoints:
            raise HTTPException(422, "model endpoint is not configured")
        if body.source != "codex":
            if codex_login.supervisor().progress().state == "pending":
                await codex_login.supervisor().cancel()
            await codex_refresh.stop()
        result = _save_sources(active=body.source, endpoints=state.endpoints)
        if body.source == "codex" and runtime_settings.current().codex_home_owned:
            codex_refresh.start(True)
        return result
