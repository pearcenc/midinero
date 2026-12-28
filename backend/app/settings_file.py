"""The app-wide settings file (story #0425).

A setting stays with the database if it changes what the books mean or what
may be done with them: ``local_timezone`` and ``query_financial_data_enabled``,
on the ``application_settings`` row. Every other runtime setting is about the
machine, the AI provider or the person using the app, and lives here, in one
JSON file the backend owns. A database is something people pass around, and a
setting that decides where financial data is sent, or whether the localhost API
needs a token, must not travel with it.

**Where.** ``MIDINERO_SETTINGS_FILE`` (``app/config.py``), or
``<app dir>/settings.json``: the repo root in a checkout, the per-user
application directory in a desktop launch, ``/data`` in the container.

**Creating it.** The first entry point to run creates it with every setting at
its default, owner-only: :mod:`app.migrate` (which may first copy the launch
database's old columns into it), ``app.serve --desktop-port``, or the app's
lifespan once the schema is at head. A deleted file is recreated the same way.

**Writing it.** Every value is validated first (``runtime_settings.coerce`` for
the registry settings), then the whole file is replaced atomically, so a crash
never leaves half a file. Reads are cached on the file's identity and
modification time, so two processes sharing one file see each other's writes.

**A broken file** stops startup with :class:`SettingsFileError`, naming the
file and the field. It is never reset to defaults. Unknown keys are ignored
with a warning.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from app import appdir, runtime_settings
from app.config import settings

log = logging.getLogger(__name__)

FILE_NAME: Final = "settings.json"

_ID = re.compile(r"^[a-f0-9]{32}$")
SANDBOX_BACKENDS: Final = ("pyodide", "pyvisor")
HELP_TOPICS: Final = ("bills", "forecast", "skip")


class SettingsFileError(RuntimeError):
    """The settings file cannot be used as it is. Startup stops on this."""

    def __init__(self, path: Path, message: str, field: str | None = None) -> None:
        where = f"{path}: {field}" if field else str(path)
        super().__init__(f"settings file {where} {message}")
        self.path = path
        self.field = field
        self.message = message


@dataclass(frozen=True, slots=True)
class _Key:
    """One key of the file: its default, and how a value is checked and written."""

    default: Any
    #: A JSON or Python value to the stored Python value; raises ValueError.
    parse: Callable[[object], Any]
    #: The stored Python value to its JSON form.
    dump: Callable[[Any], object]


def _registry_key(setting: runtime_settings.StoredSetting) -> _Key:
    def dump(value: Any) -> object:
        # A price stays exact as a string; JSON has only binary floats.
        if isinstance(value, Decimal):
            return format(value.normalize(), "f")
        return value

    return _Key(
        default=setting.default,
        parse=lambda value: runtime_settings.coerce(setting, value),
        dump=dump,
    )


def _invalid(name: str, message: str) -> runtime_settings.SettingsValidationError:
    return runtime_settings.SettingsValidationError(name, message)


def _parse_help(value: object) -> dict[str, bool]:
    if not isinstance(value, dict) or not all(
        topic in HELP_TOPICS and isinstance(flag, bool) for topic, flag in value.items()
    ):
        raise _invalid(
            "help_dismissals", f"must map {', '.join(HELP_TOPICS)} to true or false"
        )
    return dict(value)


def _parse_active_source(value: object) -> str:
    if value == "codex" or (isinstance(value, str) and _ID.fullmatch(value)):
        return value
    raise _invalid("active_model_source", "must be codex or an endpoint id")


def _parse_sources(value: object) -> str:
    """Endpoint metadata, held as the canonical JSON ``model_sources`` reads."""
    from app import model_sources  # noqa: PLC0415 - imports this module's peers

    raw = json.loads(value) if isinstance(value, str) else value
    if not isinstance(raw, dict):
        raise _invalid("custom_model_sources", "must be an object of endpoints")
    endpoints: dict[str, model_sources.Endpoint] = {}
    for key, entry in raw.items():
        if not _ID.fullmatch(str(key)) or not isinstance(entry, dict):
            raise _invalid("custom_model_sources", f"has an invalid endpoint {key!r}")
        try:
            # A file written before the classifier and research routes were
            # removed may name them.
            for routes in (entry.get("models"), entry.get("efforts")):
                if isinstance(routes, dict):
                    routes.pop("classifier", None)
                    routes.pop("research", None)
            endpoint = model_sources.Endpoint(id=key, **entry)
            model_sources.validate_url(endpoint.base_url)
            if endpoint.wire_api not in ("chat", "responses"):
                raise ValueError("wire_api must be chat or responses")
            model_sources.validate_routes(dict(endpoint.models))
            model_sources.validate_routes(dict(endpoint.efforts))
        except (TypeError, ValueError) as exc:
            raise _invalid("custom_model_sources", f"endpoint {key}: {exc}") from exc
        endpoints[key] = endpoint
    return model_sources.encoded(endpoints)


def _parse_sandbox(value: object) -> str:
    if value in SANDBOX_BACKENDS:
        return str(value)
    raise _invalid("sandbox_backend", f"must be one of {', '.join(SANDBOX_BACKENDS)}")


def _parse_adopted(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    try:
        return datetime.fromisoformat(str(value)).isoformat()
    except ValueError as exc:
        raise _invalid(
            "env_settings_adopted_at", "must be an ISO date-time or null"
        ) from exc


def _parse_chat_mcp(value: object) -> list[dict[str, Any]]:
    from app.chat_mcp import parse_services

    try:
        return parse_services(value)
    except ValueError as exc:
        raise _invalid("chat_mcp_services", "contains an invalid service") from exc


def _parse_installation(value: object) -> str | None:
    from uuid import UUID

    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("expected an installation UUID")
    return UUID(value).hex


def _same(value: Any) -> object:
    return value


#: Every key the file holds, in the order it is written.
KEYS: Final[dict[str, _Key]] = {
    **{
        setting.name: _registry_key(setting)
        for setting in runtime_settings.STORED_SETTINGS
        if not setting.per_file
    },
    "help_dismissals": _Key({}, _parse_help, _same),
    "active_model_source": _Key("codex", _parse_active_source, _same),
    "custom_model_sources": _Key("{}", _parse_sources, json.loads),
    "chat_policy_installation": _Key(None, _parse_installation, _same),
    "chat_mcp_services": _Key([], _parse_chat_mcp, _same),
    "sandbox_backend": _Key("pyodide", _parse_sandbox, _same),
    "env_settings_adopted_at": _Key(None, _parse_adopted, _same),
}

_cache: tuple[tuple[str, int, int, int], dict[str, Any]] | None = None


def path() -> Path:
    """The settings file this process uses."""
    if settings.settings_file:
        return Path(settings.settings_file).expanduser()
    return appdir.application_directory() / FILE_NAME


def exists() -> bool:
    return path().is_file()


def defaults() -> dict[str, Any]:
    return {name: copy.deepcopy(key.default) for name, key in KEYS.items()}


def parse(name: str, value: object) -> Any:
    """Validate one value for *name*; raises ``SettingsValidationError``."""
    key = KEYS.get(name)
    if key is None:
        raise _invalid(name, "is not an app-wide setting")
    try:
        return key.parse(value)
    except runtime_settings.SettingsValidationError:
        raise
    except (ValueError, TypeError) as exc:
        raise _invalid(name, str(exc)) from exc


def _load(target: Path) -> dict[str, Any]:
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SettingsFileError(target, f"is not valid JSON ({exc})") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise SettingsFileError(target, f"cannot be read ({exc})") from exc
    if not isinstance(raw, dict):
        raise SettingsFileError(target, "must hold a JSON object")
    loaded = defaults()
    for name, value in raw.items():
        if name not in KEYS:
            log.warning("ignoring unknown key %r in settings file %s", name, target)
            continue
        try:
            loaded[name] = parse(name, value)
        except runtime_settings.SettingsValidationError as exc:
            raise SettingsFileError(target, exc.message, field=name) from exc
    return loaded


def _encode(values: Mapping[str, Any]) -> str:
    document = {name: KEYS[name].dump(values[name]) for name in KEYS}
    return json.dumps(document, indent=2) + "\n"


def _temporary(target: Path, values: Mapping[str, Any]) -> Path:
    """Write *values* to a fsynced, owner-only file beside *target*."""
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, name = tempfile.mkstemp(
        dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
    )
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(_encode(values))
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            temporary.chmod(0o600)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def _remember(target: Path, values: dict[str, Any]) -> None:
    global _cache
    stat = target.stat()
    _cache = (
        (str(target), stat.st_mtime_ns, stat.st_size, stat.st_ino),
        dict(values),
    )


def ensure(initial: Mapping[str, object] | None = None) -> bool:
    """Create the file if it is missing; ``True`` when this call created it.

    *initial* overrides defaults (the one-time copy, #0425) and is validated
    strictly. An existing file is left exactly as it is.
    """
    target = path()
    if target.is_file():
        return False
    values = defaults()
    for name, value in (initial or {}).items():
        values[name] = parse(name, value)
    temporary = _temporary(target, values)
    try:
        try:
            # Create-if-absent: never replaces a file another process just made.
            os.link(temporary, target)
        except FileExistsError:
            return False
        except OSError:
            # A filesystem without hard links (exFAT on a thumb drive).
            if target.exists():
                return False
            os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    _remember(target, values)
    return True


def values() -> dict[str, Any]:
    """Every app-wide value, reread when the file has changed on disk."""
    target = path()
    try:
        stat = target.stat()
    except FileNotFoundError:
        ensure()
        stat = target.stat()
    identity = (str(target), stat.st_mtime_ns, stat.st_size, stat.st_ino)
    if _cache is not None and _cache[0] == identity:
        return dict(_cache[1])
    loaded = _load(target)
    _remember(target, loaded)
    return dict(loaded)


def update(changes: Mapping[str, object]) -> dict[str, Any]:
    """Validate *changes*, merge them into the file on disk, and replace it.

    All or nothing: one invalid value writes none. Merged into what is on disk
    now, not into the cache, so another process's write is not undone.
    """
    target = path()
    current = _load(target) if target.is_file() else defaults()
    for name, value in changes.items():
        current[name] = parse(name, value)
    temporary = _temporary(target, current)
    try:
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    _remember(target, current)
    return dict(current)


def clear_cache() -> None:
    """Forget the cached read. For tests that point the path elsewhere."""
    global _cache
    _cache = None
