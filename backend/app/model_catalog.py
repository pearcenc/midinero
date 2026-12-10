"""The models the active provider serves, for Settings (#0330/#0359).

The list follows :mod:`app.model_sources`, the same resolution model calls use:

* **ChatGPT sign-in** — ``GET <chatgpt_base_url>/codex/models?client_version=``,
  the endpoint Codex refreshes ``$CODEX_HOME/models_cache.json`` from. Only the
  models Codex lists to its own user (``visibility: "list"``) are offered. When
  the live call fails, Codex's cache file is read instead.
* **API key, a keyless provider, or a midinero endpoint** — the provider's
  ``GET <base_url>/models``.
  For the built-in ``openai`` provider, ids that cannot answer a chat or
  Responses call (embeddings, audio, images, moderation) are left out.

:func:`parse_codex_models`, :func:`parse_openai_models` and
:func:`validate_updates` are pure; :func:`catalog` does the I/O and caches the
result in memory for :data:`CACHE_SECONDS`. Nothing here returns the credential.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import httpx2

from app import codex_profile, model_sources
from app.codex_profile import ResolvedProvider

CACHE_SECONDS: Final = 300.0
FETCH_TIMEOUT_SECONDS: Final = 10.0
#: Sent when Codex's own cache does not say which client version it is.
DEFAULT_CLIENT_VERSION: Final = "0.160.1"
#: Display order for reasoning efforts; anything unknown sorts last.
EFFORT_ORDER: Final = (
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
    "ultra",
)
#: The efforts offered when the list does not say what a model supports.
FALLBACK_EFFORTS: Final = tuple(
    e for e in EFFORT_ORDER if e in codex_profile.REASONING_EFFORTS
)
#: ``openai`` model ids that cannot serve a chat or Responses call.
_NON_CHAT_ID: Final = re.compile(
    r"embedding|whisper|tts|dall-e|moderation|transcribe|audio|realtime|image|"
    r"search|sora|davinci|babbage",
    re.IGNORECASE,
)
_CACHE_FILE: Final = "models_cache.json"

#: The model route each stored setting pair belongs to.
MODEL_SETTINGS: Final = {
    "chat_model": "chat_reasoning_effort",
}


@dataclass(frozen=True, slots=True)
class ModelOption:
    """One model the provider serves. ``efforts`` is empty when unknown."""

    id: str
    display_name: str
    description: str | None = None
    efforts: tuple[str, ...] = ()
    default_effort: str | None = None
    #: What the model takes as input, e.g. ``("text", "image")``; empty when
    #: the list does not say (#0416).
    input_modalities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ModelCatalog:
    """The fetched list, or the reason there is none (``models`` then empty)."""

    models: tuple[ModelOption, ...] = ()
    source: str | None = None
    problem: str | None = None
    by_id: Mapping[str, ModelOption] = field(default_factory=dict, repr=False)

    @property
    def available(self) -> bool:
        return self.problem is None


def _catalog(models: list[ModelOption], source: str) -> ModelCatalog:
    return ModelCatalog(
        models=tuple(models), source=source, by_id={m.id: m for m in models}
    )


def _unavailable(problem: str) -> ModelCatalog:
    return ModelCatalog(problem=problem)


def _effort_key(effort: str) -> int:
    return EFFORT_ORDER.index(effort) if effort in EFFORT_ORDER else len(EFFORT_ORDER)


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def parse_codex_models(payload: object) -> list[ModelOption]:
    """The ``{"models": [...]}`` body Codex reads, as listed to Codex's user.

    Raises ``ValueError`` for a body that is not that shape.
    """
    raw = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        raise ValueError("the model list has no `models` array")
    ranked: list[tuple[int, ModelOption]] = []
    for item in raw:
        if not isinstance(item, dict) or item.get("visibility") != "list":
            continue
        slug = _text(item.get("slug"))
        if slug is None:
            continue
        levels = item.get("supported_reasoning_levels")
        efforts = sorted(
            {
                effort
                for level in (levels if isinstance(levels, list) else [])
                if isinstance(level, dict) and (effort := _text(level.get("effort")))
            },
            key=_effort_key,
        )
        modalities = item.get("input_modalities")
        priority = item.get("priority")
        ranked.append(
            (
                priority if isinstance(priority, int) else 1_000_000,
                ModelOption(
                    id=slug,
                    display_name=_text(item.get("display_name")) or slug,
                    description=_text(item.get("description")),
                    efforts=tuple(efforts),
                    default_effort=_text(item.get("default_reasoning_level")),
                    input_modalities=tuple(
                        m
                        for m in (modalities if isinstance(modalities, list) else [])
                        if isinstance(m, str)
                    ),
                ),
            )
        )
    ranked.sort(key=lambda pair: pair[0])
    return [option for _, option in ranked]


def parse_openai_models(payload: object, *, provider_id: str) -> list[ModelOption]:
    """The OpenAI-compatible ``{"data": [{"id": ...}]}`` list, sorted by id.

    Raises ``ValueError`` for a body that is not that shape.
    """
    raw = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        raise ValueError("the model list has no `data` array")
    ids = {
        model_id
        for item in raw
        if isinstance(item, dict) and (model_id := _text(item.get("id")))
    }
    if provider_id == codex_profile.OPENAI_PROVIDER:
        ids = {i for i in ids if not _NON_CHAT_ID.search(i)}
    return [ModelOption(id=i, display_name=i) for i in sorted(ids)]


def _client_version(cached: object) -> str:
    version = _text(cached.get("client_version")) if isinstance(cached, dict) else None
    return version or DEFAULT_CLIENT_VERSION


def read_codex_cache(home: Path) -> object | None:
    """Codex's ``models_cache.json`` as parsed JSON, or ``None`` if unreadable."""
    try:
        parsed: object = json.loads((home / _CACHE_FILE).read_text(encoding="utf-8"))
    except OSError, UnicodeDecodeError, ValueError:
        return None
    return parsed


def _headers(provider: ResolvedProvider) -> dict[str, str]:
    headers = dict(provider.http_headers)
    if provider.credential:
        headers["Authorization"] = f"Bearer {provider.credential}"
    if provider.auth_mode == "chatgpt":
        headers["chatgpt-account-id"] = provider.account_id or ""
    return headers


async def _get_json(
    url: str,
    provider: ResolvedProvider,
    *,
    params: dict[str, str] | None,
    transport: httpx2.AsyncBaseTransport | None,
) -> object:
    async with httpx2.AsyncClient(
        transport=transport, timeout=FETCH_TIMEOUT_SECONDS
    ) as client:
        response = await client.get(url, params=params, headers=_headers(provider))
    if response.status_code != 200:
        raise ValueError(f"the model endpoint answered HTTP {response.status_code}")
    return response.json()


async def fetch(
    provider: ResolvedProvider,
    *,
    home: Path,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> ModelCatalog:
    """Fetch the list for a resolved provider. Never raises for a bad answer."""
    url = provider.base_url.rstrip("/") + "/models"
    if provider.auth_mode == "chatgpt":
        cached = read_codex_cache(home)
        params = {"client_version": _client_version(cached)}
        try:
            payload = await _get_json(url, provider, params=params, transport=transport)
            return _catalog(parse_codex_models(payload), "ChatGPT model list")
        except (httpx2.HTTPError, ValueError) as exc:
            live_problem = (
                str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            )
        try:
            models = parse_codex_models(cached)
        except ValueError:
            return _unavailable(f"the model list could not be fetched ({live_problem})")
        fetched = cached.get("fetched_at") if isinstance(cached, dict) else None
        return _catalog(
            models, f"Codex's model cache ({fetched or 'undated'}; {live_problem})"
        )
    try:
        payload = await _get_json(url, provider, params=None, transport=transport)
        models = parse_openai_models(payload, provider_id=provider.provider_id)
    except (httpx2.HTTPError, ValueError) as exc:
        return _unavailable(
            "the model list could not be fetched "
            f"({str(exc) if isinstance(exc, ValueError) else type(exc).__name__})"
        )
    source = (
        "Custom endpoint /models"
        if provider.provider_id.startswith("midinero:")
        else f"{provider.provider_name} /models"
    )
    return _catalog(models, source)


_cached: tuple[float, tuple[str, str, str, str], ModelCatalog] | None = None


def clear_cache() -> None:
    global _cached
    _cached = None


async def catalog(
    *, transport: httpx2.AsyncBaseTransport | None = None
) -> ModelCatalog:
    """The list for the profile as it stands now, cached for a few minutes.

    The cache is keyed on the provider, so a ``codex login`` into a different
    mode or provider is not answered from the previous one's list.
    """
    global _cached
    resolution = model_sources.resolve()
    provider = resolution.provider
    if provider is None:
        return _unavailable(resolution.problem or "no Codex profile")
    home = (
        codex_profile.codex_home()
        if model_sources.current().active == "codex"
        else Path()
    )
    key = (str(home), provider.provider_id, provider.auth_mode, provider.base_url)
    now = time.monotonic()
    if _cached is not None and _cached[1] == key and now - _cached[0] < CACHE_SECONDS:
        return _cached[2]
    result = await fetch(provider, home=home, transport=transport)
    _cached = (now, key, result)
    return result


def accepts_images(catalog_: ModelCatalog, model: str) -> bool:
    """Whether the list says ``model`` takes image input (#0416).

    A model the list does not name, or names without modalities, is taken not
    to: the default is off.
    """
    option = catalog_.by_id.get(model)
    return option is not None and "image" in option.input_modalities


async def images_accepted(*models: str) -> bool:
    """Whether every model a turn may run on accepts images, per the list."""
    found = await catalog()
    return bool(models) and all(accepts_images(found, m) for m in models)


def allowed_efforts(catalog_: ModelCatalog, model: str) -> tuple[str, ...]:
    """The efforts ``model`` supports per the list, else the static fallback."""
    option = catalog_.by_id.get(model)
    return option.efforts if option is not None and option.efforts else FALLBACK_EFFORTS


def validate_updates(
    catalog_: ModelCatalog,
    updates: Mapping[str, Any],
    effective_models: Mapping[str, str],
) -> tuple[str, str] | None:
    """The first ``(field, message)`` a save must be refused for, or ``None``.

    ``effective_models`` maps each model setting to the model its route resolves
    to once ``updates`` are applied, so an effort is checked against the model
    it will actually be sent with. A model is only checked against a fetched
    list: with no list, the save goes through (#0330).
    """
    if catalog_.available:
        for name in MODEL_SETTINGS:
            value = updates.get(name)
            if value and value not in catalog_.by_id:
                return name, f"{value!r} is not offered by this provider"
    for model_setting, effort_setting in MODEL_SETTINGS.items():
        effort = updates.get(effort_setting)
        if not effort:
            continue
        model = effective_models.get(model_setting, "")
        allowed = allowed_efforts(catalog_, model)
        if effort not in allowed:
            return effort_setting, (
                f"{effort!r} is not an effort {model or 'the model'} accepts "
                f"({', '.join(allowed)})"
            )
    return None
