"""Resolve the model provider from the user's Codex profile (#0326).

Every model call the app makes goes to the provider, model and credential the
user already configured for Codex, read from ``$CODEX_HOME`` (default
``~/.codex``): ``config.toml`` names the model, reasoning effort and provider,
and ``auth.json`` holds the credential. :func:`resolve` is a pure function from
those two files' contents to a :class:`ResolvedProvider`, or to the one-line
reason there is none; :func:`load` reads the files and calls it.

The credential is either an API key or the ChatGPT sign-in tokens Codex stores
after ``codex login``. This resolver only reads them. midinero's owned-home refresh
worker (#0356) publishes complete rotated credentials separately; the external
Codex home remains CLI-managed. An expired token resolves to an actionable
sign-in reason.
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import json
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal

from app import appdir, runtime_settings

AuthMode = Literal["api_key", "chatgpt", "none"]
WireApi = Literal["responses", "chat"]

OPENAI_PROVIDER: Final = "openai"
OPENAI_BASE_URL: Final = "https://api.openai.com/v1"
#: Codex's default ``chatgpt_base_url``; the Responses endpoint is under ``codex``.
CHATGPT_BASE_URL: Final = "https://chatgpt.com/backend-api/"
REASONING_EFFORTS: Final = frozenset({"minimal", "low", "medium", "high", "xhigh"})
LOGIN_HINT: Final = (
    "sign in under Settings › AI capabilities, or run `codex login`, then retry"
)

#: Built-in providers Codex knows without a ``[model_providers.*]`` table.
_BUILT_IN: Final[Mapping[str, Mapping[str, Any]]] = {
    "openai": {
        "name": "OpenAI",
        "base_url": OPENAI_BASE_URL,
        "env_key": "OPENAI_API_KEY",
        "wire_api": "responses",
        "requires_openai_auth": True,
    },
    "oss": {
        "name": "Open Source",
        "base_url": "http://localhost:11434/v1",
        "wire_api": "chat",
    },
}


@dataclass(frozen=True, slots=True)
class ResolvedProvider:
    """Everything a model call needs. ``credential`` is never rendered."""

    provider_id: str
    provider_name: str
    auth_mode: AuthMode
    base_url: str
    wire_api: WireApi
    model: str | None
    reasoning_effort: str | None
    credential: str | None = field(default=None, repr=False)
    account_id: str | None = field(default=None, repr=False)
    http_headers: Mapping[str, str] = field(default_factory=dict, repr=False)


@dataclass(frozen=True, slots=True)
class Resolution:
    """A resolved provider, or the reason there is none (never both)."""

    provider: ResolvedProvider | None
    problem: str | None = None


def codex_home(environ: Mapping[str, str] | None = None) -> Path:
    """The selected home, with the external home left read-only (#0354)."""
    env = os.environ if environ is None else environ
    if runtime_settings.current().codex_home_owned:
        return appdir.application_directory(env) / "codex"
    raw = (env.get("CODEX_HOME") or "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".codex"


def _unconfigured(problem: str) -> Resolution:
    return Resolution(provider=None, problem=problem)


def jwt_expiry(token: str) -> dt.datetime | None:
    """The ``exp`` claim of an unverified JWT, or ``None`` if it has none."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except ValueError, binascii.Error:
        return None
    exp = claims.get("exp") if isinstance(claims, dict) else None
    if not isinstance(exp, int | float) or isinstance(exp, bool):
        return None
    try:
        return dt.datetime.fromtimestamp(exp, tz=dt.UTC)
    except OverflowError, OSError, ValueError:
        return None


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _str_map(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(k): str(v) for k, v in value.items() if isinstance(v, str)}


def _effective_config(config: Mapping[str, Any]) -> tuple[dict[str, Any], str | None]:
    """Top-level keys with the selected ``[profiles.<name>]`` laid over them."""
    effective = dict(config)
    profile_name = _text(config.get("profile"))
    if profile_name is None:
        return effective, None
    profiles = config.get("profiles")
    selected = profiles.get(profile_name) if isinstance(profiles, dict) else None
    if not isinstance(selected, dict):
        return (
            effective,
            f"config.toml selects profile {profile_name!r}, which it does not define",
        )
    effective.update(selected)
    return effective, None


def _chatgpt_credential(
    auth: Mapping[str, Any], *, now: dt.datetime
) -> tuple[str, str] | str:
    """``(access_token, account_id)`` from the sign-in tokens, or the problem."""
    tokens = auth.get("tokens")
    if not isinstance(tokens, dict):
        return f"auth.json has no ChatGPT sign-in tokens; {LOGIN_HINT}"
    access = _text(tokens.get("access_token"))
    account = _text(tokens.get("account_id"))
    if access is None or account is None:
        return f"auth.json's ChatGPT sign-in is incomplete; {LOGIN_HINT}"
    expiry = jwt_expiry(access)
    if expiry is not None and expiry <= now:
        return f"the ChatGPT sign-in in auth.json has expired; {LOGIN_HINT}"
    return access, account


def resolve(
    config_text: str | None,
    auth_text: str | None,
    environ: Mapping[str, str],
    *,
    now: dt.datetime | None = None,
) -> Resolution:
    """Resolve the provider from ``config.toml`` and ``auth.json`` contents.

    ``None`` for a file means it does not exist. A missing ``config.toml`` is
    Codex's defaults (the ``openai`` provider, no model named); a missing or
    malformed ``auth.json`` is only a problem for a provider that needs it.
    """
    moment = now or dt.datetime.now(dt.UTC)
    try:
        config = tomllib.loads(config_text) if config_text is not None else {}
    except tomllib.TOMLDecodeError:
        return _unconfigured("config.toml is not valid TOML")
    effective, problem = _effective_config(config)
    if problem is not None:
        return _unconfigured(problem)

    provider_id = _text(effective.get("model_provider")) or OPENAI_PROVIDER
    tables = config.get("model_providers")
    table = tables.get(provider_id) if isinstance(tables, dict) else None
    if not isinstance(table, dict):
        table = _BUILT_IN.get(provider_id)
    if table is None:
        return _unconfigured(
            f"config.toml selects model_provider {provider_id!r}, which it does not define"
        )

    model = _text(effective.get("model"))
    effort = _text(effective.get("model_reasoning_effort"))
    if effort is not None and effort not in REASONING_EFFORTS:
        return _unconfigured(
            f"model_reasoning_effort {effort!r} is not one Codex accepts"
        )
    wire_api: WireApi = "chat" if table.get("wire_api") == "chat" else "responses"
    if "wire_api" not in table and provider_id not in _BUILT_IN:
        wire_api = "chat"  # Codex's default for a provider table that names none
    base_url = _text(table.get("base_url"))
    if provider_id == OPENAI_PROVIDER:
        base_url = _text(environ.get("OPENAI_BASE_URL")) or base_url
    if base_url is None:
        return _unconfigured(f"model provider {provider_id!r} has no base_url")
    common: dict[str, Any] = {
        "provider_id": provider_id,
        "provider_name": _text(table.get("name")) or provider_id,
        "model": model,
        "reasoning_effort": effort,
        "http_headers": _str_map(table.get("http_headers")),
    }

    if table.get("requires_openai_auth") is True:
        return _resolve_openai_auth(
            auth_text, effective, environ, common, base_url, wire_api, now=moment
        )

    env_key = _text(table.get("env_key"))
    if env_key is None:
        return Resolution(
            ResolvedProvider(
                auth_mode="none", base_url=base_url, wire_api=wire_api, **common
            )
        )
    key = _text(environ.get(env_key))
    if key is None:
        return _unconfigured(
            f"model provider {provider_id!r} reads its key from {env_key}, which is not set"
        )
    return Resolution(
        ResolvedProvider(
            auth_mode="api_key",
            base_url=base_url,
            wire_api=wire_api,
            credential=key,
            **common,
        )
    )


def _resolve_openai_auth(
    auth_text: str | None,
    effective: Mapping[str, Any],
    environ: Mapping[str, str],
    common: dict[str, Any],
    base_url: str,
    wire_api: WireApi,
    *,
    now: dt.datetime,
) -> Resolution:
    """The ``auth.json`` credential: an API key, or the ChatGPT sign-in."""
    if auth_text is None:
        env_key = _text(environ.get("OPENAI_API_KEY"))
        if env_key is not None:
            return Resolution(
                ResolvedProvider(
                    auth_mode="api_key",
                    base_url=base_url,
                    wire_api=wire_api,
                    credential=env_key,
                    **common,
                )
            )
        return _unconfigured(
            f"no Codex credential (auth.json is missing); {LOGIN_HINT}"
        )
    try:
        auth = json.loads(auth_text)
    except ValueError:
        return _unconfigured(f"auth.json is not valid JSON; {LOGIN_HINT}")
    if not isinstance(auth, dict):
        return _unconfigured(f"auth.json is not a JSON object; {LOGIN_HINT}")

    api_key = _text(auth.get("OPENAI_API_KEY"))
    wants_chatgpt = str(auth.get("auth_mode") or "").casefold() == "chatgpt"
    if api_key is not None and not wants_chatgpt:
        return Resolution(
            ResolvedProvider(
                auth_mode="api_key",
                base_url=base_url,
                wire_api=wire_api,
                credential=api_key,
                **common,
            )
        )
    credential = _chatgpt_credential(auth, now=now)
    if isinstance(credential, str):
        return _unconfigured(credential)
    access, account = credential
    root = _text(effective.get("chatgpt_base_url")) or CHATGPT_BASE_URL
    return Resolution(
        ResolvedProvider(
            auth_mode="chatgpt",
            base_url=root.rstrip("/") + "/codex",
            wire_api="responses",
            credential=access,
            account_id=account,
            **common,
        )
    )


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def load(
    environ: Mapping[str, str] | None = None, *, now: dt.datetime | None = None
) -> Resolution:
    """Read ``config.toml`` and ``auth.json`` from the Codex home and resolve.

    Read on every call, never cached, so a ``codex login`` (or Codex's own token
    refresh) reaches the next model call without a restart.
    """
    env = os.environ if environ is None else environ
    home = codex_home(env)
    # The owned home must not silently borrow the external process's API key.
    profile_env = (
        {key: value for key, value in env.items() if key != "OPENAI_API_KEY"}
        if runtime_settings.current().codex_home_owned
        else env
    )
    try:
        config_text = _read(home / "config.toml")
        auth_text = _read(home / "auth.json")
    except OSError, UnicodeDecodeError:
        return _unconfigured(f"the Codex profile in {home} could not be read")
    if config_text is None and auth_text is None:
        return _unconfigured(f"no Codex profile at {home}; {LOGIN_HINT}")
    return resolve(config_text, auth_text, profile_env, now=now)
