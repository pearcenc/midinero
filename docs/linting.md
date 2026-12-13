# Linting

This document is the authoritative linting/formatting/type-checking standard for
the `midinero` repository. Run the [local gates](#local-gates) before pushing.
The `backend`, `frontend`, and `desktop-static` jobs in
`.github/workflows/ci.yml` enforce these checks in GitHub Actions.

## Backend: ruff

Configuration lives in `backend/ruff.toml`. Ruff is the single linter +
formatter for the Python backend.

- **Selected rules**: `E`/`W` (pycodestyle), `F` (pyflakes), `I` (isort),
  `UP` (pyupgrade), `B` (bugbear), `SIM` (simplify), `C4` (comprehensions).
- **`E501` disabled**: line length is enforced by the formatter, not by a lint
  rule, so `ruff format` and `ruff check` agree.
- **Rejected/notable**: implicit `None` returns, mutable default args (B006/B008),
  unused imports (F401), unused variables (F841).

Gates:

- `ruff check app tests` — lint must pass.
- `ruff format --check app tests` — formatting must match.

Rationale: these two commands keep the two concerns (style + correctness rules)
separate and non-overlapping, which prevents `ruff format` fighting
`ruff check`.

## Backend: mypy

Configuration lives in `backend/mypy.ini`.

- **`strict = true`**: full strict mode — no untyped defs, disallow untyped
  calls/globals, check the whole surface.
- `warn_unused_ignores` / `warn_redundant_casts` / `warn_unused_configs` keep the
  config honest (no dead suppressions).
- Missing type stubs for third-party packages are not errors
  (`ignore_missing_imports` for typed runtime packages like FastAPI/SQLAlchemy);
  the gate does not block on unannotated transitive dependencies. It uses
  typed stubs where they matter. The report review's CSS tokenizer, `tinycss2`,
  ships no type information, so `backend/mypy.ini` suppresses missing stubs for
  that package too (#0369).

Gate: `mypy app` must exit 0. Tests and gate scripts are excluded from the
strict check (they are runner/test glue, not shipped surface).

Rationale: strict typing is what makes refactors of money derivation functions
safe — the type system catches a `Decimal` ↔ `float` slip the tests might miss.

## Frontend: ESLint

Configuration lives in `frontend/eslint.config.js` (flat config).

- `@eslint/js` recommended + `typescript-eslint` recommended for TS files.
- `eslint-plugin-vue` `flat/recommended` for `.vue` SFCs, with the TS parser
  wired for `<script setup lang="ts">` and the explicitly declared
  `vue-eslint-parser` peer. Browser globals apply to app and browser-test files;
  Node globals apply to tooling, and the report renderer declares both because
  its Playwright callbacks execute in a browser (#0361).
- `eslint-config-prettier` disables stylistic rules that Prettier owns, so
  ESLint and Prettier do not fight.

Gate: `pnpm lint` (`eslint .`) must exit 0.

## Frontend: Prettier

Configuration lives in `frontend/.prettierrc` (semi-less, single quotes,
trailing commas, 88 width). `frontend/.prettierignore` excludes
`node_modules/`, `dist/`, `coverage/`, and lockfiles.

Gate: `pnpm format:check` (`prettier --check .`) must exit 0.

Rationale: Prettier owns formatting; ESLint owns correctness. Keeping the two
separate (via `eslint-config-prettier`) is the standard way to avoid
formatter/linter conflicts.

## Frontend: vue-tsc

`tsconfig.json` is **strict**: `strict: true`, plus `noUnusedLocals`,
`noUnusedParameters`, `noFallthroughCasesInSwitch`. SFC `<script setup>` is
type-checked by `vue-tsc --noEmit`.

Gate: `pnpm typecheck` (`vue-tsc --noEmit`) must exit 0.

Rationale: the frontend is TypeScript-strict so that a Vue template/component
type error fails the build before it reaches a browser.

## Desktop: the same three gates, one project over

`desktop/` is the Electron shell. It is a second pnpm project, not
a second toolchain: `desktop/eslint.config.js` is the frontend's flat config
without the Vue plugin, `desktop/.prettierrc` is byte-identical, and
`desktop/tsconfig.json` is the same strict set. Every dependency version is
pinned to the range `frontend/package.json` uses, so the two projects cannot
drift into different linters.

The main process is **plain ESM JavaScript with JSDoc types**, checked by
`tsc --noEmit` with `allowJs`/`checkJs`. That is the one difference from the
frontend and it is deliberate: Electron loads `src/main.js` directly, so there
is no build step between the file that is typechecked and the file that runs,
and the bundle copies that same file.

Gates: `pnpm lint`, `pnpm format:check`, `pnpm typecheck`, each in `desktop/`,
and `make desktop-test` for the Playwright suite that launches the real
application (plus `make desktop-check`, which launches a _copy of the built
bundle_). `make lint`, `make format-check` and `make typecheck` run the
backend, the frontend and the desktop shell. `make test` runs the shared native
gate, including the checkout Electron suite. `make all` also checks the macOS
payload and copied bundle.

The supply-chain cooldown applies here too: `desktop/pnpm-workspace.yaml`
carries the same `minimumReleaseAge` as the frontend's, and
`backend/tests/test_desktop_shell.py` fails if the two numbers ever differ. See
[`supply-chain.md`](supply-chain.md).

## Local gates

To get the same gates locally that CI enforces, wire the repo commands into a
pre-commit (or pre-push) hook:

```sh
# backend
( cd backend && uv run ruff check app tests \
    && uv run ruff format --check app tests \
    && uv run mypy app )

# frontend
( cd frontend && pnpm lint \
    && pnpm format:check \
    && pnpm typecheck \
    && pnpm test )

# desktop shell
( cd desktop && pnpm lint \
    && pnpm format:check \
    && pnpm typecheck )
```

A hook that loads the `uv`/`pnpm` environments and runs the groups above
mirrors CI's hard gates and is the lowest-friction way to keep a PR green. The
one committed hook is `.githooks/pre-push`, which runs `make supply-chain`;
`make install-hooks` enables it and refuses to replace an existing hook setup
(#0361).

## CI enforcement mapping

The mapping below applies when the workflows are enabled.

| Tool                                                | Command                                             | CI job          |
| --------------------------------------------------- | --------------------------------------------------- | --------------- |
| ruff lint                                           | `uv run ruff check app tests`                       | backend         |
| ruff format                                         | `uv run ruff format --check app tests`              | backend         |
| mypy                                                | `uv run mypy app`                                   | backend         |
| ESLint                                              | `pnpm lint`                                         | frontend        |
| Prettier                                            | `pnpm format:check`                                 | frontend        |
| vue-tsc                                             | `pnpm typecheck`                                    | frontend        |
| vitest                                              | `pnpm test`                                         | frontend        |
| ESLint (shell)                                      | `pnpm lint` in `desktop/`                           | desktop-static  |
| Prettier (shell)                                    | `pnpm format:check` in `desktop/`                   | desktop-static  |
| tsc (shell, `checkJs`)                              | `pnpm typecheck` in `desktop/`                      | desktop-static  |
| Shared native gate | `uv run --directory backend --frozen python ../scripts/run_tests.py` and its suite selectors | macos-desktop, windows-backend, windows-checkout |
| Native payload and copied bundle | platform-specific payload and bundle runners | macos-desktop, windows-desktop |
| Windows installer lifecycle | `node scripts/run-windows-installer-check.mjs` | windows-desktop |
| docs gate                                           | `python3 scripts/check-docs.py` (`make check-docs`) | backend         |

The docs gate asserts the required section headings of the guideline documents,
that `AGENTS.md` links each one, and that every relative Markdown link across
`README.md`, `AGENTS.md`, `CLAUDE.md`, `ROADMAP.md`, `docs/` and `issues/`
resolves on disk. It checks structure and references, never prose: a stale
paragraph is still a human's job ([`../AGENTS.md`](../AGENTS.md) §
_Keeping the documentation current_).

All gates are hard blocks: any non-zero exit fails the job (see
[`supply-chain.md`](supply-chain.md) for the supply-chain gates, which are
enforced the same way).

The shared supply-chain job calls `make supply-chain`; the same target is a
prerequisite of `make check` and therefore requires network access. The
reusable workflow also audits current `main` daily at 09:23 UTC (#0361).

The backend job has a 45-minute budget on Ubuntu (#0372). The coverage
runner prints the 20 slowest test durations and dumps Python thread stacks when
one test exceeds 120 seconds, so a stalled test is distinguishable from the
SQLite integration suite's accumulated filesystem cost.

`scripts/run-payload-check.sh` uses `uv run --project backend --frozen
python` for its builder and checker. The runner's system `python3` may
be older than the repository's Python 3.14 syntax and is not the application
toolchain.

Application, browser, supply-chain, desktop-static and container jobs run on
GitHub-hosted Ubuntu. The [native desktop workflow](../.github/workflows/native-build.yml)
uses the GitHub-hosted `macos-26` (ARM64) and `windows-2025` (x64) images.
The native jobs install locked dependencies and build host-specific
payloads and bundles.

The [signed macOS workflow](../.github/workflows/macos-release.yml) runs the
copied Electron bundle suite on the signed app, then verifies the notarized
DMG with `stapler`, `codesign`, and Gatekeeper. Manual runs on version tags
retain it as a workflow artifact. See [macOS GitHub Releases](../README.md#macos-github-releases).

The [Windows release workflow](../.github/workflows/windows-release.yml) checks
the native payload, installs the release executable, runs the copied-bundle
suite against the installed app and verifies uninstall. It retains the installer
and checksum as a workflow artifact. Upgrade coverage runs in the native desktop
workflow. See [Windows GitHub Releases](../README.md#windows-github-releases).

Windows CI assigns checkout suites and packaging to independent jobs so a
failed packaging job can be rerun by itself. The container job runs in parallel
with supply-chain, application, browser, static desktop and native CI. It builds Linux amd64,
runs `bash scripts/check-image-secrets.sh <image>` and
`bash scripts/check-container.sh <image>`, and checks a fresh disposable SQLite
file inside a temporary container filesystem. The
[release workflow](../.github/workflows/release.yml) runs these gates against the
version tag. Container publication waits for the image checks and every CI
gate. It stages the checked image archive, checksum and digest
instructions alongside both desktop builds after the versioned image is pushed
to GHCR. Pushes to `main` publish the checked image with commit-SHA and
moving `main` tags and record its digest in the workflow summary. PR builds do
not publish. Only superseded pull-request runs are cancelled. Native jobs use
per-ref concurrency. Container PR checks use per-ref concurrency, while
`main` and release
publication share one non-cancelling group. See
[the container instructions](../README.md#the-container-image).

Compare Windows wall time from the first Windows job start to the last Windows
job finish on the same runner image. The installer compiler reports the duration
of each compile in the packaging log. Use GitHub's attempt timestamps to measure
a failed-job rerun and the version workflow's initial start to successful draft
staging for release wall time.
