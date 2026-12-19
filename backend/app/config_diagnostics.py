"""Every non-secret setting, with its effective value and where it came from.

Story #0202. Answering "how is this deployment actually configured" used to mean
SSHing to the host and reading ``.env`` — and even then the file did not have the
answer, because a value may come from the Codex profile, from a built-in
default in :mod:`app.config`, or, since #0198, from the settings row.
This module assembles that answer so the Settings page can show it.

Two rules govern what it may emit, and both are absolute:

* **A secret value is never returned, under any role.** The Codex credential is
  reported only as configured or not, and by its auth mode. There is no query
  parameter, no role, and no build that reveals them; the value simply never
  enters a :class:`SettingReport`.
* **A credential-bearing URL is masked before it is returned.** The password in
  a connection URL is replaced with ``***`` so the host, port, and database name
  stay readable and the credential does not. The login name is *not* a
  credential and is kept, because "which principal is this connection using" is
  one of the questions the tab exists to answer.

The login→role map is not a secret, but it is a list of people's tailnet
logins, so it is reported as a *count* of mapped entries and never as names —
which is also the only part of it a reader needs from here.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit, urlunsplit

from app import (
    bind,
    codex_profile,
    llm,
    model_sources,
    reporting,
    runtime_settings,
    sandbox_hosts,
    settings_file,
    web_search,
)
from app.codex_profile import ResolvedProvider
from app.config import Settings

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Iterable

#: What produced the effective value of one setting.
SOURCE_STORED: Final = "stored"
SOURCE_ENVIRONMENT: Final = "environment"
SOURCE_DEFAULT: Final = "default"
SOURCE_CODEX_PROFILE: Final = "codex profile"

MASKED: Final = "***"
NOT_CONFIGURED: Final = "not configured"
CONFIGURED: Final = "configured"


@dataclass(frozen=True, slots=True)
class SettingReport:
    """One row of the System tab. Never carries a secret value."""

    name: str
    label: str
    group: str
    #: The effective value, already rendered and already masked. ``None`` means
    #: "nothing is set", which the UI shows as an explicit empty rather than a
    #: blank cell.
    value: str | None
    source: str
    editable: bool
    #: The retired or live environment variable, when naming one helps.
    env_var: str | None = None
    #: Why this setting has no control here, for the ones that stay
    #: environment-only on purpose.
    note: str | None = None
    #: A retired variable the deployment still sets, shown as ignored beside the
    #: stored value that is actually in effect (#0198).
    ignored_env_value: str | None = None


def mask_url_credentials(url: str | None) -> str | None:
    """Return ``url`` with its password replaced by ``***``.

    A malformed URL is reported as fully masked rather than echoed: if it cannot
    be parsed, it cannot be shown to not contain a credential.
    """
    if not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return MASKED
    if not parts.hostname:
        return MASKED
    host = parts.hostname
    if parts.port:
        host = f"{host}:{parts.port}"
    if parts.username:
        host = (
            f"{parts.username}:{MASKED}@{host}"
            if parts.password
            else f"{parts.username}@{host}"
        )
    return urlunsplit((parts.scheme, host, parts.path, parts.query, parts.fragment))


def _env_present(*names: str) -> str | None:
    """The first of ``names`` that the process environment or ``.env`` sets."""
    dotenv = runtime_settings.dotenv_values()
    for name in names:
        raw = os.environ.get(name) or dotenv.get(name)
        if raw is not None and raw.strip():
            return name
    return None


def _env_source(*names: str) -> str:
    return SOURCE_ENVIRONMENT if _env_present(*names) else SOURCE_DEFAULT


def _render_stored(setting: runtime_settings.StoredSetting, value: object) -> str:
    """One stored value as a reader wants it, not as ``NUMERIC`` stores it.

    A ``Numeric(12, 6)`` column hands back ``Decimal("0.000000")`` and a
    duration arrives as ``120.0``; both are the right number and the wrong
    thing to put in front of somebody checking their configuration.
    """
    if setting.kind == "boolean":
        return "on" if value else "off"
    if setting.kind in {"decimal", "seconds"}:
        rendered = format(Decimal(str(value)).normalize(), "f")
        return f"{rendered} {setting.units}" if setting.units else rendered
    text = str(value)
    if not text and setting.empty_means:
        lead = setting.empty_means[:1].lower() + setting.empty_means[1:]
        return f"(empty — {lead})"
    if text and setting.units:
        return f"{text} {setting.units}"
    return text or "(empty)"


def stored_reports(snapshot: runtime_settings.RuntimeSettings) -> list[SettingReport]:
    """The settings that moved into the row, with any stale variable flagged."""
    ignored = runtime_settings.retired_env_values()
    reports: list[SettingReport] = []
    for setting in runtime_settings.STORED_SETTINGS:
        stale = ignored.get(setting.name)
        reports.append(
            SettingReport(
                name=setting.name,
                label=setting.label,
                group="Application settings",
                value=_render_stored(setting, getattr(snapshot, setting.name)),
                source=SOURCE_STORED,
                editable=True,
                env_var=setting.env_var if setting.adopt_env else None,
                note=(
                    f"{setting.env_var} is still set in the environment and is "
                    "ignored; the stored value above is what is in effect."
                    if stale is not None
                    else None
                ),
                ignored_env_value=stale,
            )
        )
    return reports


def _connection_reports(settings: Settings) -> list[SettingReport]:
    env_only = "A database connection cannot be configured from the database."
    return [
        SettingReport(
            name="database_url",
            label="Application database",
            group="Connections",
            value=mask_url_credentials(settings.database_url),
            source=_env_source("MIDINERO_DATABASE_URL"),
            editable=False,
            env_var="MIDINERO_DATABASE_URL",
            note=env_only,
        ),
        SettingReport(
            name="settings_file",
            label="App-wide settings file",
            group="Connections",
            value=str(settings_file.path()),
            source=_env_source("MIDINERO_SETTINGS_FILE"),
            editable=False,
            env_var="MIDINERO_SETTINGS_FILE",
            note=(
                "Every setting except the timezone and the SQL toggle lives "
                "here, not in the database, so it does not change with the "
                "open file (#0425)."
            ),
        ),
        SettingReport(
            name="settings_copy",
            label="Copy settings on first migration",
            group="Connections",
            value="on" if settings.settings_copy else "off",
            source=_env_source("MIDINERO_SETTINGS_COPY"),
            editable=False,
            env_var="MIDINERO_SETTINGS_COPY",
            note=(
                "Whether app.migrate may copy the launch database's old "
                "app-wide values into a settings file that does not exist yet."
            ),
        ),
        SettingReport(
            name="backup_dir",
            label="Automatic backups folder",
            group="Connections",
            value=settings.backup_dir or NOT_CONFIGURED,
            source=_env_source("MIDINERO_BACKUP_DIR"),
            editable=False,
            env_var="MIDINERO_BACKUP_DIR",
            note=(
                "Set by the desktop app to <app dir>/backups. Unset, automatic "
                "backups are unavailable; no request can choose the folder."
            ),
        ),
        SettingReport(
            name="upgrade_backup",
            label="Back up before a schema upgrade",
            group="Connections",
            value="on" if settings.upgrade_backup else "off",
            source=_env_source("MIDINERO_UPGRADE_BACKUP"),
            editable=False,
            env_var="MIDINERO_UPGRADE_BACKUP",
            note=(
                "Whether app.migrate backs up a file that is behind this "
                "build before upgrading it. Off for the run after a restore."
            ),
        ),
        SettingReport(
            name="disposable_only",
            label="Copy only test databases",
            group="Connections",
            value="on" if settings.disposable_only else "off",
            source=_env_source("MIDINERO_DISPOSABLE_ONLY"),
            editable=False,
            env_var="MIDINERO_DISPOSABLE_ONLY",
            note="Set by the test runners: a backup copies only *.test.db files.",
        ),
    ]


def _identity_reports(settings: Settings) -> list[SettingReport]:
    boundary = (
        "The authorization boundary stays environment-only on purpose: an "
        "unproxied request already resolves to Admin, so a request that could "
        "also rewrite the role map would make the boundary decorative."
    )
    mapped = len(settings.identity_role_map)
    return [
        SettingReport(
            name="identity_roles",
            label="Mapped logins",
            group="Identity & roles",
            value=f"{mapped} login→role {'entry' if mapped == 1 else 'entries'}",
            source=_env_source("MIDINERO_IDENTITY_ROLES"),
            editable=False,
            env_var="MIDINERO_IDENTITY_ROLES",
            note="Counted, never named — the map is a list of tailnet logins. "
            + boundary,
        ),
        SettingReport(
            name="identity_default_role",
            label="Role for an unmapped login",
            group="Identity & roles",
            value=settings.identity_unmapped_role.value,
            source=_env_source("MIDINERO_IDENTITY_DEFAULT_ROLE"),
            editable=False,
            env_var="MIDINERO_IDENTITY_DEFAULT_ROLE",
            note=boundary,
        ),
        SettingReport(
            name="identity_anonymous_role",
            label="Role for an unidentified request",
            group="Identity & roles",
            value=settings.identity_unasserted_role.value,
            source=_env_source("MIDINERO_IDENTITY_ANONYMOUS_ROLE"),
            editable=False,
            env_var="MIDINERO_IDENTITY_ANONYMOUS_ROLE",
            note="What a request carrying no tailnet login header gets. " + boundary,
        ),
    ]


_AUTH_MODE_LABELS: Final = {
    "api_key": "API key",
    "chatgpt": "ChatGPT sign-in",
    "none": "none needed",
}


def _codex_reports() -> list[SettingReport]:
    """The active model source: mode, provider and model, never the secret."""
    resolution = llm.resolve()
    provider = resolution.provider
    custom = model_sources.current().active != "codex"
    endpoint = None
    if custom:
        profile_note = "Selected midinero endpoint; configured on AI Models and API."
        endpoint = model_sources.current().endpoints.get(model_sources.current().active)
        stored_model = bool(endpoint and endpoint.models.get("chat"))
    else:
        home = str(codex_profile.codex_home())
        owned = runtime_settings.current().codex_home_owned
        profile_note = (
            f"Read from {home} ({'midinero-owned' if owned else 'CODEX_HOME'}) on every "
            "model call. Profile selection is on AI Models and API."
        )
        stored_model = bool(runtime_settings.current().chat_model)
    model = llm.route_for("chat", provider).model or None if provider else None
    default_source, default_note = _default_source(provider, profile_note)
    return [
        SettingReport(
            name="codex_credential",
            label="Model credential" if custom else "Codex credential",
            group="AI provider",
            value=(
                _AUTH_MODE_LABELS[provider.auth_mode] if provider else NOT_CONFIGURED
            ),
            source=SOURCE_STORED if custom else SOURCE_CODEX_PROFILE,
            editable=False,
            env_var=None if custom else "CODEX_HOME",
            note=resolution.problem
            or "A secret. Only its mode is shown, under any role.",
        ),
        SettingReport(
            name="codex_provider",
            label="Model provider",
            group="AI provider",
            value=(
                f"Custom endpoint ({endpoint.wire_api})"
                if custom and endpoint
                else f"{provider.provider_name} — "
                f"{mask_url_credentials(provider.base_url)} ({provider.wire_api})"
                if provider
                else None
            ),
            source=SOURCE_STORED if custom else SOURCE_CODEX_PROFILE,
            editable=False,
            note=profile_note,
        ),
        SettingReport(
            name="codex_model",
            label="Chat model in effect",
            group="AI provider",
            value=model,
            source=SOURCE_STORED if stored_model else default_source,
            editable=False,
            note=(
                "Stored on Settings > AI Models and API."
                if stored_model
                else default_note
            ),
        ),
        *(_effort_report(role, provider, profile_note) for role in _ROLE_LABELS),
    ]


def _default_source(
    provider: ResolvedProvider | None, profile_note: str
) -> tuple[str, str]:
    """Where an empty route's value comes from: built in, or the profile (#0330)."""
    if provider is not None and provider.provider_id == "openai":
        return SOURCE_DEFAULT, "The built-in default for the OpenAI provider."
    if provider is not None and provider.provider_id.startswith("midinero:"):
        return SOURCE_STORED, "Stored on the selected midinero endpoint."
    return SOURCE_CODEX_PROFILE, profile_note


_ROLE_LABELS: Final[dict[llm.Role, tuple[str, str]]] = {
    "chat": ("Chat", "chat_reasoning_effort"),
}


def _effort_report(
    role: llm.Role, provider: ResolvedProvider | None, profile_note: str
) -> SettingReport:
    """The effort one route actually sends, and whether it is stored (#0330)."""
    label, setting = _ROLE_LABELS[role]
    if provider is not None and provider.provider_id.startswith("midinero:"):
        endpoint = model_sources.current().endpoints.get(
            provider.provider_id.removeprefix("midinero:")
        )
        stored = bool(endpoint and endpoint.efforts.get(role))
    else:
        stored = bool(getattr(runtime_settings.current(), setting))
    route = llm.route_for(role, provider) if provider else None
    default_source, default_note = _default_source(provider, profile_note)
    return SettingReport(
        name=f"{role}_reasoning_effort_in_effect",
        label=f"{label} reasoning effort in effect",
        group="AI provider",
        value=(
            f"{route.reasoning_effort or 'provider default'} ({route.model or 'no model'})"
            if route
            else None
        ),
        source=SOURCE_STORED if stored else default_source,
        editable=False,
        note="Stored on Settings > AI Models and API." if stored else default_note,
    )


def _web_search_report(provider: ResolvedProvider | None) -> SettingReport:
    """Whether the provider can search, and how, or why it cannot (#0329)."""
    stored = runtime_settings.current()
    problem = web_search.unavailable_reason(provider) if provider else None
    mode = "live" if stored.web_search_live else "cached index"
    return SettingReport(
        name="web_search",
        label="Web search",
        group="AI provider",
        value=(
            None
            if provider is None
            else f"unavailable — {problem}"
            if problem
            else f"hosted by the provider ({mode}), up to "
            f"{stored.web_search_max_uses} per turn"
        ),
        source=SOURCE_CODEX_PROFILE,
        editable=False,
        note=(
            "The provider runs the search itself; a session's search toggle "
            "attaches it. The bound and the mode are set on Settings > AI "
            "capabilities."
        ),
    )


def _provider_reports() -> list[SettingReport]:
    return [
        *_codex_reports(),
        _web_search_report(llm.resolve().provider),
    ]


def _sandbox_reports(settings: Settings) -> list[SettingReport]:
    bounds_note = (
        "A hard, server-side bound the model cannot raise. Environment-only on "
        "purpose: a safety limit editable from the app is not a limit."
    )
    both = " Applies to both sandbox backends (#0399)."
    # The variables keep their pyvisor_ names; most of these bound the local
    # backend too, so the labels say what each bounds rather than whose it is.
    bounded: Iterable[tuple[str, str, object, str]] = (
        (
            "pyvisor_max_command_len",
            "Max command or code length",
            settings.pyvisor_max_command_len,
            bounds_note
            + " It bounds a run_bash_cmd command or inline run_python code."
            + both,
        ),
        (
            "pyvisor_default_timeout_seconds",
            "Default run timeout",
            settings.pyvisor_default_timeout_seconds,
            bounds_note + both,
        ),
        (
            "pyvisor_max_timeout_seconds",
            "Max run timeout",
            settings.pyvisor_max_timeout_seconds,
            bounds_note + both,
        ),
        (
            "pyvisor_poll_timeout_seconds",
            "Pyvisor poll timeout",
            settings.pyvisor_poll_timeout_seconds,
            bounds_note + " Pyvisor only: the local backend has its own deadline.",
        ),
        (
            "pyvisor_read_file_max_chars",
            "read_file clip",
            settings.pyvisor_read_file_max_chars,
            bounds_note + both,
        ),
        (
            "pyvisor_max_file_bytes",
            "Max file size",
            settings.pyvisor_max_file_bytes,
            bounds_note + both,
        ),
    )
    reports = [
        SettingReport(
            name="pyvisor_base_url",
            label="Pyvisor server URL",
            group="Compute sandbox",
            value=settings.pyvisor_base_url or NOT_CONFIGURED,
            source=_env_source("MIDINERO_PYVISOR_BASE_URL"),
            editable=False,
            env_var="MIDINERO_PYVISOR_BASE_URL",
            note=(
                "Empty means the Pyvisor backend cannot be chosen. The local "
                "Pyodide sandbox does not use it."
            ),
        )
    ]
    reports += [
        SettingReport(
            name=name,
            label=label,
            group="Compute sandbox",
            value=str(value),
            source=_env_source(f"MIDINERO_{name.upper()}"),
            editable=False,
            env_var=f"MIDINERO_{name.upper()}",
            note=note,
        )
        for name, label, value, note in bounded
    ]
    local: Iterable[tuple[str, str, object, str]] = (
        (
            "sandbox_dir",
            "Local sandbox files",
            settings.sandbox_dir or "this checkout's sandbox/",
            "Where the Pyodide harness and its vendored files live (#0400).",
        ),
        (
            "sandbox_deno",
            "Deno host executable",
            sandbox_hosts.deno_executable(settings),
            "The pinned Deno the subprocess host runs (#0401).",
        ),
        (
            "sandbox_deno_max_heap_mb",
            "Deno host heap (MiB)",
            settings.sandbox_deno_max_heap_mb,
            bounds_note,
        ),
        (
            "sandbox_channel_fd",
            "Desktop sandbox channel",
            "connected" if settings.sandbox_channel_fd >= 0 else NOT_CONFIGURED,
            "Set only by the desktop shell: its hidden sandbox renderer (#0403).",
        ),
        (
            "sandbox_workspace_max_bytes",
            "Max workspace size",
            settings.sandbox_workspace_max_bytes,
            bounds_note,
        ),
        (
            "chat_upload_max_bytes",
            "Max chat upload size",
            settings.chat_upload_max_bytes,
            "One file attached to a chat; the workspace size bounds them all.",
        ),
    )
    reports += [
        SettingReport(
            name=name,
            label=label,
            group="Compute sandbox",
            value=str(value),
            source=_env_source(f"MIDINERO_{name.upper()}"),
            editable=False,
            env_var=f"MIDINERO_{name.upper()}",
            note=note,
        )
        for name, label, value, note in local
    ]
    return reports


def _bind_reports(settings: Settings) -> list[SettingReport]:
    """Where this process listens, and whether that is a perimeter (#0307)."""
    loopback = bind.is_loopback(settings.host)
    return [
        SettingReport(
            name="host",
            label="Bind address",
            group="Serving",
            value=settings.host,
            source=_env_source("MIDINERO_HOST"),
            editable=False,
            env_var="MIDINERO_HOST",
            note=(
                "The perimeter is the loopback interface: an unidentified "
                "request is Admin, so what keeps that safe is that nothing off "
                "this host can open a socket here. Environment-only — a bind a "
                "request could move would not be a boundary."
                if loopback
                else "NOT loopback. Anything that can reach this address gets "
                "whatever an unidentified request gets. Allowed only because "
                "MIDINERO_BIND_BEYOND_LOOPBACK is set or the anonymous role is "
                "not Admin; the app refuses to start otherwise."
            ),
        ),
        SettingReport(
            name="port",
            label="Bind port",
            group="Serving",
            value=str(settings.port),
            source=_env_source("MIDINERO_PORT"),
            editable=False,
            env_var="MIDINERO_PORT",
            note="Environment-only, for the same reason as the address above.",
        ),
        SettingReport(
            name="bind_beyond_loopback",
            label="Non-loopback bind acknowledged",
            group="Serving",
            value="yes" if settings.bind_beyond_loopback else "no",
            source=_env_source("MIDINERO_BIND_BEYOND_LOOPBACK"),
            editable=False,
            env_var="MIDINERO_BIND_BEYOND_LOOPBACK",
            note=(
                "An assertion that something in front of this bind is the "
                "perimeter. Nothing here can check it, so an acknowledged "
                "non-loopback bind is logged at every boot."
            ),
        ),
    ]


def _mode_reports(settings: Settings) -> list[SettingReport]:
    return [
        SettingReport(
            name="codex_cli",
            label="Codex CLI executable",
            group="Modes",
            value=settings.codex_cli,
            source=_env_source("MIDINERO_CODEX_CLI"),
            editable=False,
            env_var="MIDINERO_CODEX_CLI",
            note="The pinned CLI used for midinero-owned sign-in and token refresh.",
        ),
        SettingReport(
            name="static_dir",
            label="Built frontend directory",
            group="Modes",
            value=settings.static_dir or NOT_CONFIGURED,
            source=_env_source("MIDINERO_STATIC_DIR"),
            editable=False,
            env_var="MIDINERO_STATIC_DIR",
            note=(
                "When set, this process also serves the built SPA on the same "
                "port; unset, nothing is mounted and the frontend comes from "
                "the Vite dev server. Environment-only: where the assets live "
                "is a property of the image, not of the running app."
            ),
        ),
        SettingReport(
            name="mcp_enabled",
            label="Container MCP opt-in",
            group="Modes",
            value="on" if settings.mcp_enabled else "off",
            source=_env_source("MIDINERO_MCP_ENABLED"),
            editable=False,
            env_var="MIDINERO_MCP_ENABLED",
            note="Read at startup and applies only to the container entrypoint.",
        ),
        SettingReport(
            name="mcp_token_file",
            label="MCP bearer file",
            group="Modes",
            value=CONFIGURED if settings.mcp_token_file else NOT_CONFIGURED,
            source=_env_source("MIDINERO_MCP_TOKEN_FILE"),
            editable=False,
            env_var="MIDINERO_MCP_TOKEN_FILE",
            note="The container reads the bearer at startup. The file path is private.",
        ),
        SettingReport(
            name="test_mode",
            label="Test-support mode",
            group="Modes",
            value="on" if settings.test_mode else "off",
            source=_env_source("MIDINERO_TEST_MODE"),
            editable=False,
            env_var="MIDINERO_TEST_MODE",
            note=(
                "When on, the gated /test-support router is mounted for local "
                "browser e2e tests. Environment-only on purpose: it is never "
                "enabled in production, and a mode that could be switched on "
                "from the app would not be."
            ),
        ),
    ]


def environment_reports(settings: Settings) -> list[SettingReport]:
    """Every non-secret setting that deliberately stays in the environment."""
    return [
        *_connection_reports(settings),
        *_identity_reports(settings),
        *_provider_reports(),
        *_sandbox_reports(settings),
        *_bind_reports(settings),
        *_mode_reports(settings),
    ]


@dataclass(frozen=True, slots=True)
class DerivedFact:
    """An answer worth showing next to the raw settings that produce it."""

    name: str
    label: str
    value: str
    detail: str | None = None


def derived_facts(
    settings: Settings,
    *,
    financial_query_available: bool,
    financial_query_unavailable_reason: str | None,
    sandbox_backend: str | None = None,
) -> list[DerivedFact]:
    """The questions a wrong guess about this deployment is most expensive on.

    Each of these is *computed* from settings rather than being one — which is
    exactly why reading the raw values off ``.env`` never answered them.
    """
    # The anonymous role and the mapped-login count are settings rows under
    # Identity & roles already, with their source; they are not repeated here.
    return [
        DerivedFact(
            name="reporting_connection",
            label="Reporting surface",
            value=f"{len(reporting.CURATED_RELATIONS)} curated relations",
            detail=(
                "The agent's SQL reads these and nothing else. It opens the "
                "application's own database read-only — there is no second "
                "connection to configure and nothing to point elsewhere "
                "(#0304) — and an authorizer refuses every table the curated "
                "views do not go through."
            ),
        ),
        DerivedFact(
            name="financial_query",
            label="SQL financial queries",
            value="available" if financial_query_available else "unavailable",
            detail=financial_query_unavailable_reason,
        ),
        *_sandbox_facts(settings, sandbox_backend),
    ]


_BACKEND_NAMES: Final[dict[str, str]] = {
    "pyodide": "Local Python (Pyodide)",
    "pyvisor": "Pyvisor server",
}


def _sandbox_facts(settings: Settings, stored: str | None) -> list[DerivedFact]:
    """The one sandbox a chat turn gets, and why, as a single answer (#0398).

    The sandbox is always on (#0419), so a missing local host is reported as a
    configuration error rather than as a mode.
    """
    from app import sandbox

    backends = sandbox.availability(settings)
    effective = sandbox.effective_backend(stored or "pyodide", settings)
    fallback = ""
    if stored == "pyvisor" and effective != "pyvisor":
        fallback = (
            f"{_BACKEND_NAMES['pyvisor']} is selected but unavailable: "
            f"{backends['pyvisor'].reason} Chats use the local sandbox instead. "
        )
    if effective == "pyodide" and not backends["pyodide"].available:
        value = f"{_BACKEND_NAMES['pyodide']}: not installed"
        detail = (
            f"{fallback}Configuration error: {backends['pyodide'].reason} "
            "The sandbox tools stay offered, and each run reports the sandbox "
            "as unavailable until the host is installed."
        )
    elif effective == "pyodide":
        host = backends["pyodide"].host
        where = (
            "the desktop's hidden renderer" if host == "electron" else "the Deno host"
        )
        value = f"{_BACKEND_NAMES['pyodide']}, {host} host"
        detail = (
            f"{fallback}Python on this machine, in {where}: no shell, no "
            "network. Data never leaves it."
        )
    else:
        value = _BACKEND_NAMES["pyvisor"]
        detail = (
            "A remote, network-less sandbox with a shell. Rows the agent "
            "analyses there are sent to that server."
        )
    return [
        DerivedFact(
            name="compute_sandbox",
            label="Compute sandbox",
            value=value,
            detail=detail,
        )
    ]
