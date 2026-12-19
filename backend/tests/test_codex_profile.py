"""The Codex profile resolver is a pure function of two files (#0326)."""

from __future__ import annotations

import base64
import datetime as dt
import json
from pathlib import Path

import pytest

from app import codex_profile
from app.codex_profile import resolve

NOW = dt.datetime(2026, 10, 7, 12, tzinfo=dt.UTC)


def _jwt(exp: dt.datetime | None) -> str:
    claims = {} if exp is None else {"exp": int(exp.timestamp())}
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=")
    return f"e30.{payload.decode()}.sig"


def _chatgpt_auth(*, exp: dt.datetime | None = None, key: str | None = None) -> str:
    return json.dumps(
        {
            "auth_mode": "chatgpt",
            "OPENAI_API_KEY": key,
            "tokens": {
                "id_token": "id",
                "access_token": _jwt(exp or NOW + dt.timedelta(days=5)),
                "refresh_token": "refresh",
                "account_id": "acct-1",
            },
        }
    )


API_KEY_AUTH = json.dumps({"OPENAI_API_KEY": "sk-from-auth"})


def test_api_key_mode_uses_the_built_in_openai_provider() -> None:
    config = 'model = "gpt-5.1"\nmodel_reasoning_effort = "high"\n'
    provider = resolve(config, API_KEY_AUTH, {}, now=NOW).provider
    assert provider is not None
    assert provider.auth_mode == "api_key"
    assert provider.provider_id == "openai"
    assert provider.base_url == "https://api.openai.com/v1"
    assert provider.wire_api == "responses"
    assert provider.model == "gpt-5.1"
    assert provider.reasoning_effort == "high"
    assert provider.credential == "sk-from-auth"
    assert provider.account_id is None


def test_chatgpt_mode_uses_the_codex_backend_and_the_account() -> None:
    provider = resolve('model = "gpt-5.1-codex"', _chatgpt_auth(), {}, now=NOW).provider
    assert provider is not None
    assert provider.auth_mode == "chatgpt"
    assert provider.base_url == "https://chatgpt.com/backend-api/codex"
    assert provider.wire_api == "responses"
    assert provider.account_id == "acct-1"
    assert provider.credential is not None and provider.credential.startswith("e30.")


def test_auth_mode_chatgpt_wins_over_a_stale_api_key() -> None:
    provider = resolve("", _chatgpt_auth(key="sk-old"), {}, now=NOW).provider
    assert provider is not None and provider.auth_mode == "chatgpt"


def test_chatgpt_base_url_is_configurable_like_codex() -> None:
    config = 'chatgpt_base_url = "https://example.test/api/"'
    provider = resolve(config, _chatgpt_auth(), {}, now=NOW).provider
    assert provider is not None
    assert provider.base_url == "https://example.test/api/codex"


def test_an_expired_sign_in_is_an_actionable_problem() -> None:
    expired = _chatgpt_auth(exp=NOW - dt.timedelta(minutes=1))
    resolution = resolve("", expired, {}, now=NOW)
    assert resolution.provider is None
    assert resolution.problem is not None
    assert "expired" in resolution.problem
    assert "codex login" in resolution.problem


def test_a_token_without_an_expiry_is_used() -> None:
    auth = json.loads(_chatgpt_auth())
    auth["tokens"]["access_token"] = "opaque-token"
    provider = resolve("", json.dumps(auth), {}, now=NOW).provider
    assert provider is not None and provider.credential == "opaque-token"


@pytest.mark.parametrize(
    "tokens",
    [None, {"access_token": "a"}, {"account_id": "x"}, {"access_token": " "}],
)
def test_incomplete_sign_in_is_a_problem(tokens: object) -> None:
    auth = json.dumps({"auth_mode": "chatgpt", "tokens": tokens})
    resolution = resolve("", auth, {}, now=NOW)
    assert resolution.provider is None
    assert "codex login" in (resolution.problem or "")


def test_the_selected_profile_overlays_the_top_level_keys() -> None:
    config = """
model = "gpt-5.1"
model_reasoning_effort = "low"
profile = "deep"

[profiles.deep]
model = "gpt-5.1-codex-max"
model_reasoning_effort = "xhigh"
"""
    provider = resolve(config, API_KEY_AUTH, {}, now=NOW).provider
    assert provider is not None
    assert provider.model == "gpt-5.1-codex-max"
    assert provider.reasoning_effort == "xhigh"


def test_a_profile_that_is_not_defined_is_a_problem() -> None:
    resolution = resolve('profile = "missing"', API_KEY_AUTH, {}, now=NOW)
    assert resolution.provider is None
    assert "missing" in (resolution.problem or "")


CUSTOM = """
model = "llama-4"
model_provider = "local"

[model_providers.local]
name = "Local"
base_url = "http://127.0.0.1:9000/v1"
env_key = "LOCAL_KEY"
http_headers = { "X-Team" = "finance" }
"""


def test_a_custom_provider_reads_its_key_from_its_env_var() -> None:
    provider = resolve(CUSTOM, None, {"LOCAL_KEY": "local-secret"}, now=NOW).provider
    assert provider is not None
    assert provider.provider_id == "local"
    assert provider.provider_name == "Local"
    assert provider.base_url == "http://127.0.0.1:9000/v1"
    # Codex's default wire API for a provider table that names none.
    assert provider.wire_api == "chat"
    assert provider.auth_mode == "api_key"
    assert provider.credential == "local-secret"
    assert provider.http_headers == {"X-Team": "finance"}


def test_a_custom_provider_without_its_env_var_is_a_problem() -> None:
    resolution = resolve(CUSTOM, None, {}, now=NOW)
    assert resolution.provider is None
    assert "LOCAL_KEY" in (resolution.problem or "")


def test_a_custom_provider_may_name_the_responses_wire_api() -> None:
    config = CUSTOM.replace('env_key = "LOCAL_KEY"', 'wire_api = "responses"')
    provider = resolve(config, None, {}, now=NOW).provider
    assert provider is not None
    assert provider.wire_api == "responses"
    assert provider.auth_mode == "none"
    assert provider.credential is None


def test_a_provider_requiring_openai_auth_reads_auth_json() -> None:
    config = """
model_provider = "proxy"
[model_providers.proxy]
base_url = "https://proxy.example.test/v1"
wire_api = "responses"
requires_openai_auth = true
"""
    provider = resolve(config, API_KEY_AUTH, {}, now=NOW).provider
    assert provider is not None
    assert provider.base_url == "https://proxy.example.test/v1"
    assert provider.credential == "sk-from-auth"


def test_the_built_in_oss_provider_needs_no_credential() -> None:
    provider = resolve('model_provider = "oss"', None, {}, now=NOW).provider
    assert provider is not None
    assert provider.auth_mode == "none"
    assert provider.wire_api == "chat"


def test_openai_base_url_overrides_the_built_in_provider() -> None:
    environ = {"OPENAI_BASE_URL": "https://gateway.example.test/v1"}
    provider = resolve("", API_KEY_AUTH, environ, now=NOW).provider
    assert provider is not None
    assert provider.base_url == "https://gateway.example.test/v1"


def test_without_auth_json_the_openai_key_env_var_is_used() -> None:
    environ = {"OPENAI_API_KEY": "sk-env"}
    provider = resolve('model = "gpt-5.1"', None, environ, now=NOW).provider
    assert provider is not None and provider.credential == "sk-env"


@pytest.mark.parametrize(
    ("config", "auth", "needle"),
    [
        ("model = ", API_KEY_AUTH, "TOML"),
        ("", "{not json", "JSON"),
        ("", "[1, 2]", "JSON object"),
        ("", None, "auth.json is missing"),
        ('model_provider = "nowhere"', API_KEY_AUTH, "nowhere"),
        ('model_reasoning_effort = "maximal"', API_KEY_AUTH, "maximal"),
        (
            'model_provider = "x"\n[model_providers.x]\nname = "X"',
            None,
            "base_url",
        ),
    ],
)
def test_missing_or_malformed_files_are_a_problem(
    config: str, auth: str | None, needle: str
) -> None:
    resolution = resolve(config, auth, {}, now=NOW)
    assert resolution.provider is None
    assert needle in (resolution.problem or "")


def test_the_credential_is_never_in_the_repr() -> None:
    provider = resolve("", _chatgpt_auth(), {}, now=NOW).provider
    assert provider is not None
    assert provider.credential is not None
    assert provider.credential not in repr(provider)
    assert "acct-1" not in repr(provider)


def test_load_reads_codex_home(tmp_path: Path) -> None:
    (tmp_path / "config.toml").write_text('model = "gpt-5.1"', encoding="utf-8")
    (tmp_path / "auth.json").write_text(API_KEY_AUTH, encoding="utf-8")
    provider = codex_profile.load({"CODEX_HOME": str(tmp_path)}, now=NOW).provider
    assert provider is not None and provider.model == "gpt-5.1"


def test_load_without_a_profile_says_so(tmp_path: Path) -> None:
    resolution = codex_profile.load({"CODEX_HOME": str(tmp_path / "none")})
    assert resolution.provider is None
    assert "no Codex profile" in (resolution.problem or "")


def test_load_reports_an_unreadable_profile(tmp_path: Path) -> None:
    (tmp_path / "config.toml").mkdir()  # a directory cannot be read as a file
    resolution = codex_profile.load({"CODEX_HOME": str(tmp_path)})
    assert resolution.provider is None
    assert "could not be read" in (resolution.problem or "")


def test_codex_home_defaults_to_the_home_directory() -> None:
    assert codex_profile.codex_home({}) == Path.home() / ".codex"
    assert codex_profile.codex_home({"CODEX_HOME": "/x/y"}) == Path("/x/y")


def test_owned_home_switches_both_directions_without_borrowing_key(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from app import runtime_settings

    external = tmp_path / "external"
    external.mkdir()
    (external / "auth.json").write_text(API_KEY_AUTH, encoding="utf-8")
    owned = tmp_path / "app" / "codex"
    owned.mkdir(parents=True)
    (owned / "auth.json").write_text(
        API_KEY_AUTH.replace("sk-from-auth", "sk-owned"), encoding="utf-8"
    )
    env = {
        "CODEX_HOME": str(external),
        "MIDINERO_APP_DIR": str(tmp_path / "app"),
        "OPENAI_API_KEY": "sk-process-key",
    }
    try:
        assert codex_profile.codex_home(env) == external
        first = codex_profile.load(env).provider
        assert first is not None
        runtime_settings.install(
            replace(runtime_settings.DEFAULTS, codex_home_owned=True)
        )
        assert codex_profile.codex_home(env) == owned
        second = codex_profile.load(env).provider
        assert second is not None and second.credential == "sk-owned"
        (owned / "auth.json").unlink()
        assert codex_profile.load(env).provider is None
        runtime_settings.reset()
        assert codex_profile.load(env).provider == first
        assert (external / "auth.json").is_file()
    finally:
        runtime_settings.reset()


@pytest.mark.parametrize("expiry", [1e300, 10**200, float("nan"), float("inf"), -1e300])
def test_unrepresentable_token_expiry_is_ignored(expiry: int | float) -> None:
    payload = base64.urlsafe_b64encode(json.dumps({"exp": expiry}).encode()).rstrip(
        b"="
    )
    assert codex_profile.jwt_expiry(f"e30.{payload.decode()}.sig") is None
