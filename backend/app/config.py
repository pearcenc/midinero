"""Application configuration.

Settings are read from the environment (and an optional ``.env`` file) with the
``MIDINERO_`` prefix, e.g. ``MIDINERO_DATABASE_URL``. A real ``.env`` is never
committed; ``.env.example`` documents the available keys.

The model provider and its credential are not here at all: they come from the
user's Codex profile, through :mod:`app.codex_profile` (#0326), and so does web
search, which the provider runs itself (#0329). No API key is configured here.

**This module is not the whole configuration.** Feature #0197 split it in two.
What stays here is what a running process must not be able to rewrite about
itself: the connections and credentials (a database setting cannot live in the
database), the authorization boundary (a role map the request could edit would
be decorative), and the safety bounds and modes the model is documented as
unable to raise. Everything a single user reasonably changes — the date basis,
the model routes, the chat liveness budgets — is served
by :mod:`app.runtime_settings`: the two that belong to one set of books on the
``application_settings`` row, the rest in the app-wide settings file
(:mod:`app.settings_file`, #0425).
A setting that moved is **removed** from here rather than left as a second
source of truth; ``app/runtime_settings.py`` names each one and the retired
``MIDINERO_*`` variable it used to read.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app import appdir
from app.bind import check_bind
from app.identity import (
    DEFAULT_ANONYMOUS_ROLE,
    Role,
    parse_role,
    parse_role_map,
)

# A checkout's `.env`, resolved from this file's location so the backend reads
# the same file regardless of the process cwd. A bundle has no `.env` and this
# path is inside it; pydantic-settings treats a missing file as normal, which is
# what makes the same code work both ways (#0311).
_REPO_ROOT_ENV = Path(__file__).resolve().parents[2] / ".env"

# Where the database lives, decided by :mod:`app.appdir`: beside a writable
# checkout, or under the per-user application directory when there is no
# checkout to be beside (#0311). `MIDINERO_DATABASE_URL` overrides either.
_DEFAULT_DB_PATH = appdir.database_path()


@lru_cache(maxsize=8)
def _cached_role_map(raw: str) -> Mapping[str, Role]:
    """Parse the role map once per distinct configured value.

    The map is consulted on every request; re-parsing the string each time would
    be pure waste. The result is wrapped read-only so a shared cache entry cannot
    be mutated by a caller.
    """
    return MappingProxyType(parse_role_map(raw))


class Settings(BaseSettings):
    """Runtime configuration for the backend."""

    model_config = SettingsConfigDict(
        env_prefix="MIDINERO_",
        env_file=_REPO_ROOT_ENV,
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    # SQLAlchemy async database URL. One SQLite file, through aiosqlite (#0303).
    # The default is `app/appdir.py`'s answer: beside a writable checkout, or
    # under the per-user application directory in a bundle (#0311).
    database_url: str = f"sqlite+aiosqlite:///{_DEFAULT_DB_PATH}"

    # The app-wide settings file (#0425): the settings about the machine, the AI
    # provider or the person, which must not change when the database does.
    # Empty means `<app dir>/settings.json`. Separate from MIDINERO_APP_DIR so a
    # test gets its own file while the Codex home and provider
    # tokens stay where they are.
    settings_file: str = ""

    # Startup-only container MCP transport (#0480). The credential lives in a file.
    mcp_enabled: bool = False
    mcp_token_file: str = ""
    # Whether `app.migrate` copies the app-wide columns of the database it
    # migrates into a settings file that does not exist yet (#0425). The
    # desktop shell turns it off for every file opened from the menu (#0426).
    settings_copy: bool = True

    # Where automatic backups go (#0457): the desktop shell sets it to
    # `<app dir>/backups`. Empty means automatic backups are unavailable.
    # Environment-only, so no request can choose where a backup is written.
    backup_dir: str = ""
    # Whether `app.migrate` backs up a file that is behind this build's
    # revision before upgrading it (#0458). The shell turns it off for the
    # migration after a restore: the backup being restored is that copy.
    upgrade_backup: bool = True
    # Set by the test runners: `app.backup` then copies only `*.test.db`
    # files, the name rule in `scripts/disposable_db.py` (#0452).
    disposable_only: bool = False

    # Agent-authored SQL (#0114) used to connect as a separate restricted
    # principal on its own DSN, and bug #0218 made "is that the database the app
    # is serving?" a fact established by connecting rather than inferred from
    # two settings. With one file the property is stronger and needs no setting
    # at all: the agent opens ``database_url`` read-only, so there is nothing to
    # point anywhere else (#0304). ``MIDINERO_AGENT_DATABASE_URL`` is retired.

    # ---- Proxy-asserted identity & roles (features #0183/#0193) -------------
    # Authorization only — there is still no authentication, no user model, and
    # nothing about identity is persisted. A proxy in front of the app may
    # assert the requester's login in ``X-Tailscale-User-LoginName``; these
    # three settings turn that login, or its absence, into one of two roles.
    # Nothing in this fork deploys such a proxy (#0307) — the perimeter is the
    # loopback bind above — but the path is kept and still works.
    #
    # ``identity_roles`` (MIDINERO_IDENTITY_ROLES) is a login→role map written
    # either as JSON or as ``login=Role`` pairs; empty is valid and means every
    # identified login falls to the default. ``identity_default_role``
    # (MIDINERO_IDENTITY_DEFAULT_ROLE) is what an identified-but-unmapped login
    # gets, and it is ``ReadOnly`` so a forgotten entry cannot be a silent grant.
    #
    # ``identity_anonymous_role`` (MIDINERO_IDENTITY_ANONYMOUS_ROLE) is what a
    # request carrying *no* login header gets. It is ``Admin``: the fail-open
    # rule ``make dev``, pytest, and the browser e2e suite all run on, and the
    # single-user app whose perimeter is the loopback bind rather than the
    # header. Setting it to ``ReadOnly`` makes an unproxied request read-only —
    # including a local dev run, which is the trap to know about before doing it.
    identity_roles: str = ""
    identity_default_role: str = Role.READ_ONLY.value
    identity_anonymous_role: str = DEFAULT_ANONYMOUS_ROLE.value

    @field_validator("identity_roles")
    @classmethod
    def _valid_identity_roles(cls, value: str) -> str:
        parse_role_map(value)  # fail loudly at boot, never silently at a request
        return value

    @field_validator("identity_default_role", "identity_anonymous_role")
    @classmethod
    def _valid_identity_role(cls, value: str) -> str:
        parse_role(value)
        return value

    @property
    def identity_role_map(self) -> Mapping[str, Role]:
        """The parsed, normalized login→role map (keys trimmed + case-folded)."""
        return _cached_role_map(self.identity_roles)

    @property
    def identity_unmapped_role(self) -> Role:
        """Role given to an identified login the map does not name."""
        return parse_role(self.identity_default_role)

    @property
    def identity_unasserted_role(self) -> Role:
        """Role given to a request that asserted no identity at all."""
        return parse_role(self.identity_anonymous_role)

    # ---- where this process listens (story #0307) ---------------------------
    # The perimeter is the loopback interface, so that is the default and any
    # other value is a decision somebody took. ``app/bind.py`` refuses a
    # non-loopback bind while an unidentified request would be Admin, unless
    # ``bind_beyond_loopback`` asserts there is a perimeter in front of it — an
    # assertion about a network this process cannot see, so it is reported at
    # every boot rather than trusted quietly.
    host: str = "127.0.0.1"
    port: int = 8000
    bind_beyond_loopback: bool = False

    @property
    def bind_warning(self) -> str | None:
        """The loud report for an acknowledged non-loopback bind, if any."""
        return check_bind(
            self.host,
            self.identity_unasserted_role,
            acknowledged=self.bind_beyond_loopback,
        )

    # Directory of the built frontend (``pnpm build`` → ``frontend/dist``).
    # Empty means the bundle is NOT mounted, which is what keeps ``make dev``,
    # pytest and the Playwright suite on the Vite dev server exactly as before.
    # Set it and one uvicorn serves both the SPA and the API on one port — the
    # container's whole request path (#0212). Environment-only: where the assets
    # live is a property of the image, not something a running app may re-point.
    static_dir: str = ""

    # MIDINERO_TEST_MODE=1 mounts the gated /test-support router for
    # Playwright browser tests against a disposable database.
    test_mode: bool = False

    # ---- AI Chat (feature #0044) --------------------------------------------
    # The model provider, its model and its credential come from the user's
    # Codex profile (app/codex_profile.py, #0326), not from here. The model
    # route overrides, the search bound and the liveness budgets live in the
    # app-wide settings file (#0197, #0425).
    # The executable used only for midinero-owned device sign-in and refresh. A
    # desktop bundle and the container supply their verified payload path.
    codex_cli: str = "codex"

    # ---- Pyvisor compute sandbox (feature #0068) ----------------------------
    # Base URL of the Pyvisor compute service (typically a Tailscale private
    # host, no auth in front of it). When empty, the four sandbox agent tools
    # (``list_dir``/``read_file``/``write_file``/``run_bash_cmd``) are NOT
    # registered and compute is disabled. Set
    # MIDINERO_PYVISOR_BASE_URL to enable (e.g.
    # https://pyvisor.example.com).
    pyvisor_base_url: str = ""
    # Hard, server-side bounds for every compute run. The model cannot raise
    # these; the tool clamps/validates against them before any request (see
    # app/pyvisor_client.py for the matching defaults).
    pyvisor_max_command_len: int = 8000
    pyvisor_default_timeout_seconds: int = 30
    pyvisor_max_timeout_seconds: int = 120
    pyvisor_poll_timeout_seconds: float = 120.0
    # Client-side clip for the ``read_file`` tool: a file longer than this (in
    # chars) is truncated before it is returned to the model, with ``truncated``
    # set and guidance to read the rest via ``run_bash_cmd``. Independent of
    # Pyvisor's own server-side output cap. ``write_file`` is independently
    # bounded per command and across its overwrite/append chunks.
    pyvisor_read_file_max_chars: int = 100_000
    pyvisor_max_file_bytes: int = 10_000_000
    # ---- Local Python sandbox (feature #0397) --------------------------------
    # Where the harness (`worker.mjs`, `host-deno.mjs`) and its vendored
    # Pyodide live. Empty means this checkout's `sandbox/`; the image and the
    # desktop payload name their own copy. Which backend is used is the
    # `sandbox_backend` settings row (#0398); these say only where things are.
    sandbox_dir: str = ""
    # The Deno executable for the subprocess host (#0401). Empty means the
    # pinned one `make sandbox-fetch` puts under `sandbox/vendor/deno/`.
    sandbox_deno: str = ""
    # V8 heap cap for the Deno host, in MiB.
    sandbox_deno_max_heap_mb: int = 1024
    # The inherited socket the desktop shell's hidden sandbox renderer answers
    # on (#0403). Set only by the shell; -1 means there is no such channel.
    sandbox_channel_fd: int = -1
    # The whole workspace crosses to the host on every run, so it is capped.
    sandbox_workspace_max_bytes: int = 50_000_000
    # One file the user attaches to a chat (#0413); the workspace cap above
    # still bounds them all together.
    chat_upload_max_bytes: int = 20_000_000

    @model_validator(mode="after")
    def _refuse_an_unsafe_bind(self) -> Settings:
        """Fail at boot, not at the first request from the next machine (#0307)."""
        _ = self.bind_warning  # raises UnsafeBindError on the refused combination
        return self


settings = Settings()
