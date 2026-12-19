"""midinero-managed model endpoints and their separate credential files (#0358)."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from app import appdir, codex_profile

WireApi = Literal["chat", "responses"]
_ID = re.compile(r"^[a-f0-9]{32}$")
_ROLES = frozenset({"chat"})


@dataclass(frozen=True, slots=True)
class Endpoint:
    id: str
    name: str
    base_url: str
    wire_api: WireApi
    models: dict[str, str] = field(default_factory=dict)
    efforts: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Sources:
    active: str = "codex"
    endpoints: dict[str, Endpoint] = field(default_factory=dict)


_current = Sources()


def current() -> Sources:
    return _current


def install(row: object) -> Sources:
    """Install metadata from the settings row, without opening token files."""
    global _current
    raw = json.loads(getattr(row, "custom_model_sources", "{}"))
    endpoints = {
        key: Endpoint(id=key, **value)
        for key, value in raw.items()
        if _ID.fullmatch(key)
    }
    _current = Sources(
        active=getattr(row, "active_model_source", "codex"),
        endpoints=endpoints,
    )
    return _current


def reset() -> None:
    global _current
    _current = Sources()


def encoded(endpoints: dict[str, Endpoint]) -> str:
    return json.dumps(
        {
            key: {
                "name": value.name,
                "base_url": value.base_url,
                "wire_api": value.wire_api,
                "models": value.models,
                "efforts": value.efforts,
            }
            for key, value in endpoints.items()
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def validate_url(value: str) -> str:
    """HTTPS remotely; HTTP only for literal loopback or localhost."""
    url = value.strip().rstrip("/")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise ValueError("base URL is invalid") from exc
    if (
        not host
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or any(char.isspace() for char in url)
    ):
        raise ValueError(
            "base URL must have a host and no credentials, query or fragment"
        )
    if port is not None and port == 0:
        raise ValueError("base URL has an invalid port")
    if parts.scheme == "https":
        return url
    if parts.scheme != "http":
        raise ValueError("base URL must use HTTPS, or HTTP on loopback")
    if host == "localhost":
        return url
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        raise ValueError("HTTP is allowed only on loopback")
    return url


def validate_routes(values: dict[str, str]) -> dict[str, str]:
    if not set(values) <= _ROLES:
        raise ValueError("model routes must be chat")
    for value in values.values():
        if len(value) > 200 or any(
            ord(char) < 32 or ord(char) == 127 for char in value
        ):
            raise ValueError("model route value is invalid")
    return {key: value.strip() for key, value in values.items()}


def _token_dir() -> Path:
    directory = appdir.application_directory() / "provider_tokens"
    if directory.is_symlink():
        raise OSError("provider credential directory cannot be a symlink")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        directory.chmod(0o700)
    return directory


def credential_files_stamp() -> tuple[tuple[str, int, int, int], ...]:
    """Detect credential file changes without opening credentials or creating folders."""
    directory = appdir.application_directory() / "provider_tokens"
    if directory.is_symlink():
        return ()
    stamps = []
    try:
        for path in directory.iterdir():
            if _ID.fullmatch(path.name):
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    continue
                stamps.append(
                    (path.name, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)
                )
    except FileNotFoundError:
        return ()
    return tuple(sorted(stamps))


def _token_path(endpoint_id: str) -> Path:
    if not _ID.fullmatch(endpoint_id):
        raise ValueError("invalid endpoint id")
    return _token_dir() / endpoint_id


def has_token(endpoint_id: str) -> bool:
    path = _token_path(endpoint_id)
    return path.is_file() and not path.is_symlink()


def read_token(endpoint_id: str) -> str | None:
    path = _token_path(endpoint_id)
    if path.is_symlink():
        return None
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError, UnicodeDecodeError:
        return None


def write_token(endpoint_id: str, token: str) -> None:
    if not token.strip() or len(token) > 8192 or "\n" in token or "\r" in token:
        raise ValueError("token must be a nonempty single line")
    destination = _token_path(endpoint_id)
    if destination.is_symlink():
        raise OSError("provider credential path cannot be a symlink")
    fd, raw_path = tempfile.mkstemp(prefix=".token-", dir=destination.parent)
    temporary = Path(raw_path)
    try:
        if os.name != "nt":
            os.chmod(temporary, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(token.strip())
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def delete_token(endpoint_id: str) -> None:
    _token_path(endpoint_id).unlink(missing_ok=True)


@contextmanager
def retiring_token(endpoint_id: str) -> Iterator[None]:
    """Remove a token with rollback if the paired metadata commit fails."""
    path = _token_path(endpoint_id)
    backup = path.parent / f".retired-{uuid.uuid4().hex}"
    if path.exists() or path.is_symlink():
        os.replace(path, backup)
    try:
        yield
    except BaseException:
        if backup.exists() or backup.is_symlink():
            os.replace(backup, path)
        raise
    else:
        backup.unlink(missing_ok=True)


def resolve() -> codex_profile.Resolution:
    state = current()
    if state.active == "codex":
        return codex_profile.load()
    endpoint = state.endpoints.get(state.active)
    if endpoint is None:
        return codex_profile.Resolution(None, "the selected model endpoint is missing")
    token = read_token(endpoint.id)
    if token is None:
        return codex_profile.Resolution(
            None, "the selected model endpoint needs a token"
        )
    return codex_profile.Resolution(
        codex_profile.ResolvedProvider(
            provider_id=f"midinero:{endpoint.id}",
            provider_name=endpoint.name,
            auth_mode="api_key",
            base_url=endpoint.base_url,
            wire_api=endpoint.wire_api,
            model=endpoint.models.get("chat") or None,
            reasoning_effort=endpoint.efforts.get("chat") or None,
            credential=token,
        )
    )
