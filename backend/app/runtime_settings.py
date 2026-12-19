"""The durable, runtime-editable application settings (features #0197, #0423).

:mod:`app.config` is read **once**, at import, into the ``settings`` singleton.
That is right for the things a running process cannot change — the database URL
it is already connected with, the role map its authorization boundary is built
on, the bounds the model is documented as unable to raise. It is wrong for the
settings a single user actually turns: which model answers, what timezone the
dates mean, how long a turn may run.

Those live here instead, each with exactly **one** home (#0425):

* **per file** — ``local_timezone`` (and ``query_financial_data_enabled``, read
  by the agent-tool routes) are columns on the database's
  ``application_settings`` row, because they change what one set of books means
  or what may be done with it;
* **app-wide** — every other setting is in the settings file
  (:mod:`app.settings_file`), because it is about the machine, the AI provider
  or the person, and must not change when the desktop app opens another file.

The matching ``MIDINERO_*`` environment variable is gone from :mod:`app.config`
rather than left behind as a second value that can disagree with the first.

How a value reaches a caller
----------------------------
:func:`current` returns an immutable :class:`RuntimeSettings` snapshot, and is
synchronous so :mod:`app.clock` — which every derivation asks "what day is it" —
does not have to become async. The snapshot is refreshed from the row and the
file

* once at startup (:func:`bootstrap`),
* at the start of every HTTP request (``RuntimeSettingsMiddleware``), and
* immediately after a settings write.

so a change takes effect on the next request with no restart. Holding the
snapshot still *within* one request is deliberate: a chat turn keeps the budgets
it started with rather than having its deadline move mid-flight (#0201).
The desktop port is the exception: the shell reads it before starting the
backend, so changing it requires a desktop restart (#0389).

Adopting a retired variable, once
---------------------------------
The first boot that finds ``env_settings_adopted_at`` unset in the settings file
adopts, once, any retired app-wide variable the deployment still sets, and
records that it ran so a later boot cannot repeat it or overwrite a value that
has since been changed through the API. ``local_timezone`` is per file and is
never adopted: a new file's zone comes from the machine (#0311, #0425).

After that, a retired variable that is still set is **reported, not obeyed**:
every boot logs one warning per stale variable naming the setting, the stored
value in effect, and the ignored environment value. It is a warning, not a
failure — a leftover ``.env`` line must not stop the app from starting — and it
names values only for these settings, none of which is a secret.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

#: The repo-root ``.env``, resolved the same way :mod:`app.config` resolves it.
#: Adoption reads it directly rather than through the settings model, because
#: the model deliberately no longer carries a field for anything that has moved.
_REPO_ROOT_ENV: Final = Path(__file__).resolve().parents[2] / ".env"


class SettingsValidationError(ValueError):
    """A rejected settings value, naming the field that was wrong."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


@dataclass(frozen=True, slots=True)
class StoredSetting:
    """One runtime-editable setting: how to name it, bound it, and show it."""

    name: str
    label: str
    #: Which Settings tab the control belongs on: ``general``, ``ai``, or
    #: ``advanced`` (#0200/#0201).
    group: str
    #: How a client renders and validates it: ``text``, ``timezone``,
    #: ``integer``, ``decimal``, ``seconds``, ``boolean``, or — a select filled
    #: from the provider's model list (#0330) — ``model`` or ``effort``.
    kind: str
    default: Any
    help: str
    units: str | None = None
    minimum: Decimal | None = None
    maximum: Decimal | None = None
    #: ``True`` when ``minimum`` is a strict bound (``> 0``, not ``>= 0``).
    exclusive_minimum: bool = False
    #: ``True`` when clearing the field is meaningful (see ``empty_means``).
    allow_empty: bool = False
    empty_means: str | None = None
    #: ``True`` for a setting that changes financial numbers or desktop access,
    #: gated on ``canWrite``; ``False`` for operational state, which follows the
    #: agent-tool toggles and stays editable by a ReadOnly viewer (#0185).
    write_gated: bool = False
    #: Whether a retired ``MIDINERO_*`` variable once set this. New settings
    #: never had one. Only app-wide ones are adopted; the rest are warned about.
    adopt_env: bool = True
    #: ``True`` when the value lives on the database's row rather than in the
    #: app-wide settings file (#0425).
    per_file: bool = False

    @property
    def env_var(self) -> str:
        """The retired ``MIDINERO_*`` variable this setting used to read."""
        return f"MIDINERO_{self.name.upper()}"


def _effort(name: str, label: str, help_: str) -> StoredSetting:
    return StoredSetting(
        name=name,
        label=label,
        group="ai",
        kind="effort",
        default="",
        help=help_,
        allow_empty=True,
        empty_means="Use the default reasoning effort",
    )


def _seconds(
    name: str, label: str, default: float, help_: str, maximum: int
) -> StoredSetting:
    return StoredSetting(
        name=name,
        label=label,
        group="advanced",
        kind="seconds",
        default=float(default),
        help=help_,
        units="seconds",
        minimum=Decimal(0),
        maximum=Decimal(maximum),
        exclusive_minimum=True,
    )


#: Every setting that has moved out of the environment, into the row or the
#: settings file. The order is the order the Settings page renders them in.
STORED_SETTINGS: Final[tuple[StoredSetting, ...]] = (
    StoredSetting(
        name="local_timezone",
        label="Local timezone",
        group="general",
        kind="timezone",
        default="America/New_York",
        help=(
            "The app's single date basis. Overdue days, forecast horizons, "
            "snapshot ages, and the chat agent's idea of “today” are "
            "all answered from this zone, by the application and by the "
            "reporting schema alike."
        ),
        write_gated=True,
        per_file=True,
    ),
    StoredSetting(
        name="desktop_port",
        label="Localhost port",
        group="general",
        kind="integer",
        default=0,
        minimum=Decimal(0),
        maximum=Decimal(65535),
        help=(
            "Desktop app only. Use 0 to choose an available port automatically, "
            "or enter a fixed port for other local clients. The listener stays "
            "on 127.0.0.1. Restart the desktop app to apply a port change."
        ),
        write_gated=True,
        adopt_env=False,
    ),
    StoredSetting(
        name="desktop_token_required",
        label="Require localhost access token",
        group="general",
        kind="boolean",
        default=True,
        help=(
            "Desktop app only. Require a fresh random token each launch; "
            "the desktop window connects automatically. Turn off to allow "
            "browsers and other programs on this computer full access without "
            "a token. Takes effect immediately."
        ),
        write_gated=True,
        adopt_env=False,
    ),
    StoredSetting(
        name="codex_home_owned",
        label="Use a midinero-owned Codex profile",
        group="ai",
        kind="boolean",
        default=False,
        help=(
            "Use a separate Codex home in the application directory. "
            "The external profile is left untouched."
        ),
        write_gated=True,
    ),
    StoredSetting(
        name="chat_model",
        label="Chat model",
        group="ai",
        kind="model",
        default="",
        help=(
            "The model that answers a chat turn. "
            "The provider and credential come from the Codex profile; the list "
            "is what that provider serves."
        ),
        allow_empty=True,
        empty_means="Use the default model",
    ),
    _effort(
        "chat_reasoning_effort",
        "Chat reasoning effort",
        "How hard the chat model reasons before it answers.",
    ),
    StoredSetting(
        name="web_search_max_uses",
        label="Searches per turn",
        group="ai",
        kind="integer",
        default=3,
        help=(
            "Only search steps count; page opens and finds are page reads. "
            "Once a chat turn has made this many searches, its later model "
            "requests carry no search. The provider may run several searches "
            "inside one response and accepts no per-response cap, so a turn "
            "can pass this by what its last response ran."
        ),
        units="searches",
        minimum=Decimal(1),
        maximum=Decimal(10),
    ),
    StoredSetting(
        name="web_search_live",
        label="Live web search",
        group="ai",
        kind="boolean",
        default=False,
        help=(
            "On lets a search fetch live pages; off searches the provider's "
            "cached index only, as Codex's default cached mode does."
        ),
    ),
    _seconds(
        "chat_model_read_timeout_seconds",
        "Provider read timeout",
        120.0,
        "How long one model request may take before it is abandoned.",
        3600,
    ),
    _seconds(
        "chat_model_idle_timeout_seconds",
        "Idle timeout",
        180.0,
        "How long a turn may go without a streamed token or completed tool step.",
        3600,
    ),
    _seconds(
        "chat_turn_timeout_seconds",
        "Whole-turn deadline",
        1800.0,
        (
            "The outer bound on a turn, including tools, approvals and "
            "retries. Provider retries cannot extend a turn past it."
        ),
        86400,
    ),
    _seconds(
        "chat_sse_heartbeat_seconds",
        "SSE heartbeat",
        15.0,
        "How often the event stream emits a keep-alive frame while a turn runs.",
        300,
    ),
    StoredSetting(
        name="chat_model_retries",
        label="Provider retries",
        group="advanced",
        kind="integer",
        default=0,
        help=(
            "How many times a failed provider call is retried. Retries run "
            "inside the whole-turn deadline, never past it."
        ),
        units="retries",
        minimum=Decimal(0),
        maximum=Decimal(10),
    ),
)

SETTINGS_BY_NAME: Final[dict[str, StoredSetting]] = {s.name: s for s in STORED_SETTINGS}


@dataclass(frozen=True, slots=True)
class RuntimeSettings:
    """An immutable snapshot of the stored settings, as callers see them."""

    desktop_token_required: bool = True
    desktop_port: int = 0
    local_timezone: str = "America/New_York"
    codex_home_owned: bool = False
    chat_model: str = ""
    chat_reasoning_effort: str = ""
    web_search_max_uses: int = 3
    web_search_live: bool = False
    chat_model_read_timeout_seconds: float = 120.0
    chat_model_idle_timeout_seconds: float = 180.0
    chat_turn_timeout_seconds: float = 1800.0
    chat_sse_heartbeat_seconds: float = 15.0
    chat_model_retries: int = 0


#: The built-in defaults, which are also the column defaults the migration
#: writes and the defaults the Settings page shows beside each control. The
#: registry and the dataclass state them twice — once for the API contract, once
#: for typing — and a test asserts the two never drift.
DEFAULTS: Final = RuntimeSettings()

_current: RuntimeSettings = DEFAULTS


def current() -> RuntimeSettings:
    """The snapshot in effect for this request/turn."""
    return _current


def install(snapshot: RuntimeSettings) -> None:
    """Replace the in-process snapshot (startup, per-request refresh, writes)."""
    global _current
    _current = snapshot


def reset() -> None:
    """Restore the built-in defaults. For tests and for a bare, unmigrated boot."""
    install(DEFAULTS)
    from app import model_sources

    model_sources.reset()


# ---- validation -------------------------------------------------------------


def _coerce_bool(setting: StoredSetting, value: object) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().casefold()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    raise SettingsValidationError(setting.name, "must be true or false")


def _check_range(setting: StoredSetting, number: Decimal) -> None:
    low, high = setting.minimum, setting.maximum
    if low is not None:
        if setting.exclusive_minimum and number <= low:
            raise SettingsValidationError(setting.name, f"must be greater than {low}")
        if not setting.exclusive_minimum and number < low:
            raise SettingsValidationError(setting.name, f"must be at least {low}")
    if high is not None and number > high:
        raise SettingsValidationError(setting.name, f"must be at most {high}")


def _coerce_number(setting: StoredSetting, value: object) -> Decimal:
    if isinstance(value, bool):
        raise SettingsValidationError(setting.name, "must be a number")
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise SettingsValidationError(setting.name, "must be a number") from exc
    if not number.is_finite():
        raise SettingsValidationError(setting.name, "must be a finite number")
    _check_range(setting, number)
    return number


def coerce(setting: StoredSetting, value: object) -> Any:
    """Validate ``value`` for ``setting``, returning it in its stored type.

    Every write goes through this, whether it arrived from the API, from a
    one-shot adoption of a retired variable, or from a test. Validation that
    used to fail only at boot — a bad IANA zone, a non-positive timeout — fails
    here instead, so the request is rejected and nothing is stored.
    """
    if setting.kind == "boolean":
        return _coerce_bool(setting, value)
    if setting.kind == "integer":
        number = _coerce_number(setting, value)
        if number != number.to_integral_value():
            raise SettingsValidationError(setting.name, "must be a whole number")
        return int(number)
    if setting.kind == "seconds":
        return float(_coerce_number(setting, value))
    if setting.kind == "decimal":
        return _coerce_number(setting, value)

    text = str(value).strip()
    if not text:
        if setting.allow_empty:
            return ""
        raise SettingsValidationError(setting.name, "must not be empty")
    if setting.kind == "timezone":
        try:
            ZoneInfo(text)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise SettingsValidationError(
                setting.name, "must be a valid IANA timezone name"
            ) from exc
    return text


def coerce_updates(updates: dict[str, object]) -> dict[str, Any]:
    """Validate a whole update payload before any of it is applied.

    All-or-nothing on purpose: a rejected write changes nothing, so a client
    never has to reason about which half of its payload landed.
    """
    coerced: dict[str, Any] = {}
    for name, value in updates.items():
        setting = SETTINGS_BY_NAME.get(name)
        if setting is None:
            raise SettingsValidationError(name, "is not a configurable setting")
        coerced[name] = coerce(setting, value)
    return coerced


# ---- reading the row and the file -----------------------------------------


def snapshot(row: object, app_wide: Mapping[str, Any]) -> RuntimeSettings:
    """Build a snapshot from the database's row and the settings file's values.

    Tolerates a row that predates a column (an unmigrated fixture) by falling
    back to that setting's default rather than failing the request.
    """
    values: dict[str, Any] = {}
    for setting in STORED_SETTINGS:
        stored = (
            getattr(row, setting.name, None)
            if setting.per_file
            else app_wide.get(setting.name)
        )
        if stored is None:
            values[setting.name] = setting.default
        elif setting.kind == "seconds":
            values[setting.name] = float(stored)
        elif setting.kind == "decimal":
            values[setting.name] = Decimal(str(stored))
        else:
            values[setting.name] = stored
    return replace(DEFAULTS, **values)


def _install_all(row: object, app_wide: Mapping[str, Any]) -> RuntimeSettings:
    from types import SimpleNamespace  # noqa: PLC0415

    from app import model_sources  # noqa: PLC0415

    built = snapshot(row, app_wide)
    install(built)
    model_sources.install(SimpleNamespace(**app_wide))
    return built


async def load(session: AsyncSession) -> RuntimeSettings:
    """Read the row and the settings file, install the snapshot, and return it."""
    from app import repositories as repo  # noqa: PLC0415
    from app import settings_file  # noqa: PLC0415

    row = await repo.get_application_settings(session)
    return _install_all(row, settings_file.values())


async def refresh() -> RuntimeSettings:
    """Reload the snapshot on a session of this function's own making.

    For the callers that have no request session to borrow — the per-request
    middleware. A settings file that broke
    while the app runs keeps the last good snapshot, with a warning.
    """
    from app import settings_file  # noqa: PLC0415
    from app.db import SessionFactory  # noqa: PLC0415

    try:
        async with SessionFactory() as session:
            return await load(session)
    except settings_file.SettingsFileError as exc:
        log.warning("%s; keeping the settings already in effect", exc)
        return current()
    except Exception:  # pragma: no cover - an unreachable DB is /health's job
        log.debug("could not refresh application settings", exc_info=True)
        return current()


# ---- the one-shot adoption of retired environment variables -----------------


def _parse_dotenv(path: Path) -> dict[str, str]:
    """A deliberately small ``KEY=VALUE`` reader for the repo-root ``.env``.

    Adoption cannot go through :mod:`app.config`: the whole point is that the
    settings model no longer carries a field for anything that has moved. The
    process environment is checked first — that is how ``scripts/lib/db.sh``
    supplies these — and the file second, because ``.env`` is the documented
    single source of truth and a bare ``uv run uvicorn`` never exports it.
    """
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError, UnicodeDecodeError:
        return values
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, raw = stripped.partition("=")
        value = raw.strip().strip("'\"")
        if value:
            values[key.strip()] = value
    return values


def dotenv_values() -> dict[str, str]:
    """The repo-root ``.env`` as a mapping, for callers that must see it too.

    The diagnostics tab reports where each value came from, and a variable set
    only in ``.env`` (never exported) is still set as far as a reader is
    concerned.
    """
    return _parse_dotenv(_REPO_ROOT_ENV)


def retired_env_values() -> dict[str, str]:
    """``{setting name: raw value}`` for every retired variable still set."""
    dotenv = _parse_dotenv(_REPO_ROOT_ENV)
    found: dict[str, str] = {}
    for setting in STORED_SETTINGS:
        if not setting.adopt_env:
            continue
        raw = os.environ.get(setting.env_var) or dotenv.get(setting.env_var)
        if raw is not None and raw.strip():
            found[setting.name] = raw.strip()
    return found


def _render(setting: StoredSetting, value: object) -> str:
    """A retired setting's value as one short, log- and UI-safe string."""
    if setting.kind == "boolean":
        return "on" if value else "off"
    return str(value) if str(value) else "(empty)"


async def bootstrap(session: AsyncSession) -> RuntimeSettings:
    """Create the settings file if needed, adopt retired variables once, warn
    about stale ones, and install the snapshot.

    Called from the application lifespan once the schema is at head, so a
    server started on an unmigrated database never creates the file before
    :mod:`app.migrate` has had the chance to copy into it (#0425).
    """
    from app import repositories as repo  # noqa: PLC0415
    from app import settings_file  # noqa: PLC0415

    settings_file.ensure()
    app_wide = settings_file.values()
    present = retired_env_values()

    if app_wide.get("env_settings_adopted_at") is None:
        adopted: dict[str, Any] = {}
        for name, raw in present.items():
            setting = SETTINGS_BY_NAME[name]
            if setting.per_file:
                continue
            try:
                adopted[name] = coerce(setting, raw)
            except SettingsValidationError as exc:
                log.warning(
                    "ignoring invalid %s during one-shot settings adoption: %s",
                    setting.env_var,
                    exc.message,
                )
        app_wide = settings_file.update(
            {**adopted, "env_settings_adopted_at": datetime.now(UTC)}
        )
        if adopted:
            log.info(
                "adopted %d environment setting(s) into the settings file: %s",
                len(adopted),
                ", ".join(sorted(adopted)),
            )

    row = await repo.get_application_settings(session)
    built = _install_all(row, app_wide)
    for name, raw in present.items():
        setting = SETTINGS_BY_NAME[name]
        log.warning(
            "%s is set but no longer read; %s is stored as %s (ignoring %s)",
            setting.env_var,
            setting.name,
            _render(setting, getattr(built, name)),
            raw,
        )
    return built


class RuntimeSettingsMiddleware:
    """Refresh the snapshot once per HTTP request.

    Pure ASGI, like :class:`app.authz.IdentityMiddleware` and for the same
    reason: it must not wrap the response body, or the chat SSE stream stops
    being exactly what the route returned.

    One row read and one settings-file ``stat`` per request is the price of "a
    change takes effect without a restart" for a single-user app, and it buys the property that matters more
    than the read does: the values are pinned for the whole request, so a turn
    cannot have its deadline moved out from under it mid-flight.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope["path"] != "/mcp":
            await refresh()
        await self.app(scope, receive, send)
