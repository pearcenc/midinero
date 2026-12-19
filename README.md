# midinero

Midinero is a personal finance app you can run on your desktop or serve over
HTTP. Its self-contained MS Money importer lives in
`backend/app/mnymoney/`.

![midinero desktop app showing the cash flow forecast and AI chat](docs/assets/midinero-cash-flow-forecast-and-ai-chat.png)

## Features

- **Accounts and transactions** — Track balances and record withdrawals,
  deposits, and transfers between accounts.
- **AI chat** — Ask questions about your finances, investigate unfamiliar
  charges, and generate reports. Use natural language to add or edit
  transactions, manage scheduled bills and deposits, and label spending in
  bulk. Review and approve proposed changes before they take effect.
- **Bills and deposits** — Schedule one-time or recurring payments and income,
  then match them to transactions in your ledger.
- **Cash flow forecast** — See how upcoming bills, deposits, and credit card
  payments affect your bank balance day by day.
- **Budget** — Compare planned and actual spending and income by label, then
  open any actual total to see the transactions behind it.
- **Search and labels** — Find transactions across accounts and apply a label
  to all matching transactions at once.
- **Imports** — Preview and import QFX statements from your bank or credit
  card issuer, or bring in your financial history from Microsoft Money.

## Try it out

I use midinero every day, but it’s still early-stage software and it has bugs.

The desktop apps should be easy to download and run. Head to
[GitHub Releases](https://github.com/pearcenc/midinero/releases) and choose
the download for your computer.

- **Mac (Apple silicon)** — Open the `.dmg` and drag midinero to Applications.
- **Windows (x64)** — Download and run the installer ending in `-setup.exe`.

Running the web version in a container takes more setup. See
[The container image](#the-container-image) for instructions.

## Repository layout

```
backend/     uv-managed FastAPI service (Python 3.14, SQLAlchemy 2, aiosqlite)
frontend/    pnpm-managed Vue 3 + Vite + TypeScript (strict) + ECharts app
desktop/     pnpm-managed Electron shell: the window and the backend process
sandbox/     the local Python sandbox's harness, pinned Pyodide and Deno (#0397)
deploy/      the container entrypoint
docs/        the canonical engineering guideline documents
issues/      one file per feature/story/bug (see docs/issue-tracking.md)
scripts/     repo-wide gate scripts (lockfile, cooldown, tests, docs checks)
.github/     GitHub Actions definitions
Dockerfile   the web-server image, built in CI and published on main and GitHub Releases
```

## Engineering guidelines (authoritative)

The documents in `docs/` are the canonical engineering standards for this
repository. [`AGENTS.md`](AGENTS.md) links every one of them and says which to
update when; they are enforced by `scripts/` and CI:

- [`docs/architecture.md`](docs/architecture.md) — layout, layering, money rules,
  the configuration split
- [`docs/database.md`](docs/database.md) — connection scoping; read it before
  touching a database
- [`docs/testing.md`](docs/testing.md) — testing doctrine and coverage policy
- [`docs/linting.md`](docs/linting.md) — backend + frontend lint/type rules
- [`docs/supply-chain.md`](docs/supply-chain.md) — vulnerability scanning,
  hash pinning, the 7-day cooldown policy

## Bills and the cash forecast

Schedules plan bank cash. Budget Only bills dismiss elapsed allowances without
a payment while retaining future forecast and Budget amounts; label actual spending.
Use ordinary bills for payments you record or reconcile. See [Using scheduled bills and the cash forecast](docs/bill-workflow.md)
for direct payments, card-paid utility bills, unused expenses and grocery
allowances, plus the current card payoff assumptions. Question-mark buttons in
Bills, Forecast and Skip provide the same guidance in the app.

## Budget

Open **Budget** in the sidebar to compare today's plan with actual spending and
inflows over an inclusive period. Choose all labels, one label or
**Unlabelled**. Planned figures use today's forward twelve-month schedules,
scaled to the selected period; they are not historical plan snapshots. The page
defaults to the last 90 days and offers 30/60/90 days, year to date, twelve
months, two years, all time and custom dates. Paired bars compare planned and
actual spending and deposits. One-time bills and deposits appear as dated
amounts separately from the recurring rate; finite and overdue exceptions are
also shown. Admins can choose visible labels; Unlabelled always remains visible,
and household totals retain the full selected scope. Transfers are excluded; positive
refunds appear as inflows. Click an actual amount to inspect its exact ledger
scope. The privacy eye masks every monetary figure. Budget uses the same
labels as the ledger and recurring plan.

### Labels

The ledger editor and bill/deposit forms offer one **Label** selector. Choose
one label or clear it; manage names and colors in **Settings › Labels**.
Search supports labelled and unlabelled rows and replaces or clears a label
across all selected results, including rows outside the loaded page.

Each record carries at most one label. Migrating an older file collapses its
classifications to one: an explicit Budget category wins, otherwise the lowest
attached tag id, otherwise the record stays unlabelled. Keep a backup before
upgrading; the discarded associations cannot be recovered by downgrade.
New imports infer a label only from a unique historical consensus, and re-imports
preserve explicit assignments. Manual Enter inherits its series label unless
explicitly replaced or cleared. Reconciliation preserves an existing bank label
and otherwise inherits the manual or series label. Transfers may carry labels
but remain excluded from Budget actuals. A label in use cannot be deleted.

## Develop and test on macOS arm64 or Windows x64

Install Git, Node.js 24 with Corepack, and uv. The backend uses Python 3.14
from `backend/.python-version`. uv can provision it. If your workstation
requires an approved Python installation, pass its executable to
`uv sync --python <path-to-python> --no-managed-python --frozen --directory backend`.
Run these commands from the checkout root in a macOS terminal or Windows
PowerShell:

```sh
corepack enable
corepack install --global pnpm@11.22.0
uv sync --frozen --directory backend
pnpm --dir frontend install --frozen-lockfile
pnpm --dir desktop install --frozen-lockfile
pnpm --dir frontend exec playwright install chromium
```

Use `pnpm.cmd` on Windows if PowerShell blocks the `.ps1` shim. A first run
downloads the locked project dependencies, Electron, Playwright Chromium,
and hash-verified Pyodide and Deno. The shared gate runs on the host without
Docker, WSL, Make, or a JDK. Electron needs a desktop session.

```sh
uv run --directory backend --frozen python ../scripts/run_tests.py
```

This runs the Deno harness, backend pytest with coverage, frontend Vitest,
browser Playwright, and the Electron checkout suite. It reports each suite
and returns a failure exit code if any suite fails. Browser tests start
their own backend and Vite on temporary loopback ports, and test data and
settings live in disposable files. On macOS, `make test` runs the same gate.

For focused work, append a suite name to the same command.

| Suite | Name and optional arguments | macOS Make target |
| --- | --- | --- |
| Backend coverage | `backend` | `make backend-test` |
| Frontend units | `frontend src/utils/money.test.ts` | `make frontend-test` |
| Browser E2E | `e2e e2e/budget.spec.ts --repeat-each=2` | `make e2e` |
| Deno harness | `sandbox --filter "inline code"` | `make sandbox-test` |
| Electron checkout | `desktop e2e/sandbox.spec.ts` | `make desktop-test` |

For focused backend work without the coverage floor, use
`uv run --directory backend --frozen python -m pytest tests/test_money.py`.
Run `uv run --directory backend --frozen python ../sandbox/fetch.py` first if
the backend tests need the real Deno host.

For everyday development, fetch the sandbox and migrate once, then run the
last two commands in separate terminals. Open <http://127.0.0.1:5173> for
frontend live reload.

```sh
uv run --directory backend --frozen python ../sandbox/fetch.py
uv run --directory backend --frozen python -m app.migrate
uv run --directory backend --frozen python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
pnpm --dir frontend dev --host 127.0.0.1 --port 5173
```

To launch the Electron app from the checkout, build with
`pnpm --dir frontend build`, fetch Pyodide with
`uv run --directory backend --frozen python ../sandbox/fetch.py --pyodide-only`,
then run `pnpm --dir desktop start`. For platform-specific payload, bundle
and installer checks, see [The desktop app](#the-desktop-app).

## Host-local launchers

On a checkout with the Git-ignored launchers under `.local/`, run these from
the repository root. Use `py -3` in place of `python3` on Windows if needed.

| Mode | Command |
| --- | --- |
| Browser development | `python3 .local/run-browser-dev.py` |
| Build and run the checkout's container | `python3 .local/run-container-build.py` |
| Download and run the GHCR container | `python3 .local/run-container-download.py` |
| Electron development | `python3 .local/run-electron-dev.py` |
| Download and run packaged Electron | `python3 .local/run-electron-release.py` |

Each launcher uses a fresh, writable SQLite snapshot for its session. The
container download reports registry errors, and the packaged Electron launcher
reports missing releases or platform ZIPs before copying the database. See
`.local/README.md` for the host's SSH setup and launcher options.

Run `python3 .local/clean-prod-copies.py` to preview cleanup under
`~/.midinero-prod-copies/`. Add `--apply` to delete finished session
directories, including their database copies, settings, and logs.

## Quick start (backend)

```sh
cd backend
uv sync --frozen          # reproducible install (verifies hashes)
cp ../.env.example ../.env  # root, gitignored: connections and keys
uv run python -m app.migrate   # create or upgrade ../midinero.db
uv run python -m app.serve     # binds MIDINERO_HOST:MIDINERO_PORT (loopback)
curl localhost:8000/health
```

**The application database is one SQLite file** (#0303): `midinero.db` beside
the checkout unless `MIDINERO_DATABASE_URL` says otherwise. Deleting it is how
you reset one; `*.db` is gitignored because the file is your financial records.

**Most settings are not in `.env`.** The timezone, the model routes and
the chat liveness budgets are configured **in the app**,
on the Settings page, and take effect without a restart (feature #0197). `.env`
keeps only what a running process must not be able to rewrite about itself: the
connections and credentials, the identity/role map, and the sandbox safety
bounds. Settings › System lists every non-secret setting with its effective
value and where that value came from — no shell required. See
[`docs/architecture.md`](docs/architecture.md#configuration-what-moves-and-what-does-not).

### AI Chat model and search (optional feature)

The `/chat` page is **AI Chat** (feature #0044, `docs/ai-chat.md`). Its model
comes from the selected **Codex profile** (#0326). By default, the provider and
credential live in `~/.codex/config.toml` and `~/.codex/auth.json` (or
`$CODEX_HOME`). On OpenAI it
runs modest built-in defaults — `gpt-6.1-sol` for chat, `gpt-6-luna` for research,
both at `low` effort — unless you pick others on
**Settings › AI Models and API**, from the models that provider serves (#0330).
Another provider defaults to the profile's own model and effort. For the
default, external profile, install Codex and sign in once — an API key or
ChatGPT sign-in both work — and the app uses the same account:

```sh
codex login
```

Stored chats and reports remain readable before a model is configured. Creating
or continuing a chat still requires a usable model source.

Alternatively, select **Custom Codex Profile** in Settings › AI Models and API.
midinero then uses its own profile under the application directory (`codex/`) and
shows device sign-in controls there. The one-time code is shown only to the
browser that starts sign-in; an administrator can cancel an attempt or sign
out. The CLI is included in the desktop payload and container image. A source
checkout uses `codex` on PATH or the executable set by `MIDINERO_CODEX_CLI`.
Sign-in accepts releases that emit the supported OpenAI device-code prompt.
This owned home persists alongside the database when the application
directory is retained; protect that directory as you would any credential.
The external profile remains managed with the Codex CLI.

midinero refreshes a selected owned-home ChatGPT sign-in before token expiry; an
expired or revoked sign-in asks you to sign in again. You can also configure a
named OpenAI-compatible endpoint under **Settings › AI Models and API** by choosing
**Custom API**. Select
its Chat Completions or Responses format, set separate chat and research
models, and submit its bearer token. midinero stores endpoint metadata
in SQLite and the token in a private file under the application directory;
the token is never displayed again. Switching sources preserves the inactive
Codex profile and endpoint settings. For remote use, place the whole app behind
an authenticated, encrypted perimeter before submitting a token or device code.
To change an endpoint's URL, remove its token first and then set a token for
the new URL.

**Web search** is the Codex provider's hosted search (#0329), turned on per chat
session. midinero-managed endpoints do not advertise hosted search, including those
using Responses. Without a usable active model source every
`/api/chat/*` endpoint returns an explicit 503 naming what is missing. Per chat
session you can also enable **data access** (`tools_enabled`) so the agent can
read and — after your explicit approval in the chat — write financial data (see
`docs/ai-chat.md`).

**Compute sandbox (#0397).** The agent always has a sandbox (#0419). **Local
Python (Pyodide)** is the default; **Settings › AI capabilities** offers one
switch, **Use Pyvisor instead of the local sandbox**, enabled only when a
Pyvisor server is configured. If the local sandbox is not installed, the System
tab reports it as a configuration error with the command that fixes it.

- **Local Python** runs CPython 3.14 (Pyodide) on this machine, with no shell and
  no network, so your data never leaves it. The agent gets `sandbox_capabilities`,
  `list_dir`, `read_file`, `write_file` and `run_python`, over a durable folder
  per chat kept beside the database and deleted with the chat. The desktop app
  and the container image include it. In a checkout, fetch the pinned Pyodide
  and Deno once — `make dev` does this for you:

  ```sh
  make sandbox-fetch   # verified into sandbox/vendor/ (gitignored)
  make sandbox-test    # the harness and the host-boundary tests
  ```

- **Pyvisor** is available when `MIDINERO_PYVISOR_BASE_URL` is set (e.g.
  `https://pyvisor.example.com`): five shell-like tools — `sandbox_capabilities`,
  `list_dir`, `read_file`, `write_file`, `run_bash_cmd` — in a durable,
  **no-network** remote sandbox (one lazily-created `chat-<uid>` sandbox per chat
  session); no key is needed (it's a Tailscale private service). Rows the agent
  analyses there are sent to that server. `write_file` uses bounded
  overwrite/append chunks, so it can stage a file larger than one command.

See `docs/architecture.md` § The local Python sandbox and `docs/ai-chat.md` for
the security posture.

## Quick start (frontend)

```sh
cd frontend
pnpm install --frozen-lockfile
pnpm dev                  # Vite dev server proxies /health and /api to the backend
```

## The desktop app

In **Settings › General**, **Require localhost access token** is checked by
default: Electron connects automatically using a fresh random token each launch.
Uncheck it to allow other browsers and programs on this computer full access
without a token; the change takes effect immediately. **Localhost port** is `0`
for an automatically chosen port, or a fixed port from `1` to `65535` (which must
be available). Restart the desktop app after changing the port. The listener
always stays on `127.0.0.1`.
These two controls are enabled only in the Electron window. In an ordinary
browser they are disabled with an explanation, even when tokenless access is on.

```sh
cd desktop && pnpm install --frozen-lockfile && cd ..
make desktop        # build the application bundle
make desktop-dev    # or: run the shell straight from this checkout
```

To try the app on a fictional household instead — realistic, and none of it
real:

```sh
make demo-db            # demo/midinero.db plus demo/statements/*.qfx
make desktop-dev-demo   # build SPA and launch Electron on the demo database
```

The database covers three years ending today. The last week is left out of it
and written as a QFX statement for each account with activity that week, in
`demo/statements/`. Most bills
from that week were entered by hand, so only a few are past due. Importing the
statements is how to try the import flow, and `card-a.qfx` repeats a few days
already in the ledger, to show duplicate detection. The Cash Flow Forecast is
deliberately tight: joint checking dips to a few hundred dollars within the next
couple of months but never below zero, and each card shows two statement
payments in the 90-day view. `make demo-db` refuses if
`demo/midinero.db` or `demo/statements/` exists; move `demo/` aside to start
again. `DEMO_SEED=7 make demo-db` gives a different household.

To use the demo database in the packaged app, choose **File › Open…** and pick
`demo/midinero.db` (or a copy of it). The app's own database is left alone;
**File › Open Recent** switches back, and the next launch reopens whichever
file was open last (#0426).

To share a demo on a thumb drive, copy the packaged app and the generated
demo database. The recipient can open the copied database from the File menu.

`make desktop` produces
`desktop/dist/midinero-darwin-arm64/midinero.app`: the Electron shell, the built
SPA, and a runtime payload carrying its own CPython, the locked dependencies,
the migrations, the digest-verified MS Money decoder and a `jlink` JRE. Copy it
anywhere and double-click it; it needs no repository, no system Python, no `uv`,
no Java and no database server.

Three things to know about it:

- **It is not a release.** The bundle is **unsigned and unnotarized**. Built here
  and copied here, no quarantine attribute is applied, so it launches; a copy
  that arrives from somewhere else will raise a Gatekeeper prompt, and clicking
  through (Control-click → Open, or System Settings → Privacy & Security) is the
  accepted answer.
- **It is built for this machine's architecture** — macOS on Apple Silicon — and
  is not portable to another. The payload carries native extensions and a JRE.
- **It is ~490 MB**, almost all of it the interpreter, the JRE and Electron.

**Where its data lives.** One SQLite file in the per-user application directory:
`~/Library/Application Support/midinero/midinero.db`. Backing up is copying that
file (quit the app first, so it has checkpointed its `-wal`); deleting the app's
data is deleting that directory. **File › New…** and **File › Open…** create
and open other database files anywhere; each has a `.lock` file beside it while
a backend has it open (#0426). The settings that belong to the machine rather
than to a set of books — the AI provider and models, the localhost port and
token setting — are in `settings.json` beside it, not in the database (#0425). The bundle itself is read-only and holds no
data. `MIDINERO_APP_DIR` overrides the location, and a checkout keeps its
database beside itself.

### GitHub Releases

1. Push a fresh `vMAJOR.MINOR` or `vMAJOR.MINOR.PATCH` tag from `main`.

   ```sh
   git fetch origin main
   git tag v0.1 FETCH_HEAD
   git push origin refs/tags/v0.1
   ```

2. Wait for [Prepare release](.github/workflows/release.yml) to finish. The
   workflow stages the macOS DMG, Windows installer and checksum, and Linux
   amd64 container archive, checksum, and pull instructions on one draft
   GitHub Release. The versioned GHCR image is pushed before staging.
3. Open the draft from the workflow summary, review the assets and release
   notes, and publish it when ready. New drafts include an unsigned installer
   note for Windows users.

To retry a release, rerun **Prepare release** or run it manually on the same
unpublished version tag. The draft is staged after all three builds pass.
A tag such as `v0.1` gives the desktop apps version `0.1.0`. GitHub Releases and
GHCR use the exact tag `v0.1`.

### macOS GitHub Releases

The [signed macOS workflow](.github/workflows/macos-release.yml) builds an
Apple Silicon DMG containing `midinero.app` and an Applications shortcut.
Configure a GitHub Actions environment named `macos-release` and restrict its
deployment refs to version tags (`v*`). Add these environment secrets:

| Secret | Value |
|---|---|
| `MACOS_CERTIFICATE_P12_BASE64` | Base64 of the password-protected Developer ID Application `.p12` containing its private key |
| `MACOS_CERTIFICATE_PASSWORD` | The password chosen when exporting the `.p12` |
| `APPLE_ID` | Apple Account email used for notarization |
| `APPLE_TEAM_ID` | Team ID from Apple Developer membership details |
| `APPLE_APP_SPECIFIC_PASSWORD` | The Apple Account app-specific password used by `notarytool` |

In Keychain Access, open **login → My Certificates**, select the **Developer ID
Application** entry with its private key, then choose **File → Export Items**
and save as **Personal Information Exchange (`.p12`)**. Choose a password for
the export. To copy the encoded file directly to the clipboard on macOS, run
`base64 -i /path/to/developer-id.p12 | tr -d '\n' | pbcopy` and paste into the
secret field. Keep the `.p12` outside the repository.

The workflow signs the app and DMG, runs the copied-app suite, notarizes the DMG,
staples the ticket, and checks Gatekeeper acceptance. It produces
`midinero-MAJOR.MINOR.PATCH-macos-arm64.dmg`. Run the macOS workflow manually on
an existing version tag to download its artifact from Actions.

### Windows GitHub Releases

The [Windows release workflow](.github/workflows/windows-release.yml) creates the
per-user Inno Setup installer, `midinero-MAJOR.MINOR.PATCH-windows-x64-setup.exe`,
and its `.sha256` file on `windows-2025`. It runs the installer, launches a copy
of the installed app with disposable data, and verifies uninstall. Run the
Windows workflow manually on a version tag to download the installer from Actions.

Windows users download and run the `setup.exe` from the release. The SHA-256
file is for download verification. The installer is unsigned, so Windows
SmartScreen may warn or block the download or launch.

### Platform-specific desktop checks

**macOS arm64.** Install a JDK 21 with `jlink`, then run
`make desktop`, `make payload-check`, and `make desktop-check`. The payload
check runs with a minimal PATH and tests read-only operation. The bundle check
launches a copy in a temporary directory with a disposable database.

**Windows x64 desktop.** Use a Windows machine or a disposable Windows x64
VM with an interactive desktop. With Python 3.14, uv, pnpm, and JDK 21
installed, build the portable directory and check a copied launch:

```powershell
uv sync --frozen --directory backend
Set-Location frontend
pnpm.cmd install --frozen-lockfile
pnpm.cmd build
Set-Location ..
backend\.venv\Scripts\python.exe scripts\build_payload.py
uv run --project backend --frozen python scripts/check_payload.py
Set-Location desktop
pnpm.cmd install --frozen-lockfile
pnpm.cmd bundle
Set-Location ..
node.exe scripts\run-windows-bundle-check.mjs
```

The output is `desktop\dist\midinero-win32-x64\`. The bundle check uses a
temporary copy and a guarded `*.test.db`. Both platforms exercise first launch,
QFX import, relaunch, narrow-width Budget, packaged reports, and workflow help.
Pass a Playwright spec path or `--grep` to either bundle check to focus a run.

To build an installer from that Windows x64 directory:

```powershell
backend\.venv\Scripts\python.exe scripts\build_windows_installer.py
```

The bundle must contain the `bundle.json` that `desktop/bundle.js` writes. The builder downloads the pinned, digest-checked Inno
Setup compiler into a temporary portable installation. Output goes to
`desktop\dist\installers\` with metadata and a SHA-256 sidecar. Program files
install per-user beneath `%LOCALAPPDATA%\Programs\midinero\app-<version>`;
the database and settings remain beneath `%LOCALAPPDATA%\midinero`. Upgrades
point the Start Menu shortcut at the new program version. Older program folders
remain until uninstall, which removes installed program files and keeps data.
Quit the app before upgrading or removing it. Downgrades are unsupported.

For installer verification, create two versioned bundles with
`node.exe desktop\bundle.js --app-version 0.1.0` and `--app-version 0.1.1`,
wrapping each with `build_windows_installer.py --test-install --output <directory>`
before the next bundle overwrites the build directory. Then run:

```powershell
node.exe scripts\run-windows-installer-check.mjs <first-setup.exe> <upgrade-setup.exe>
```

The runner verifies both digests and their test-only installer identity before
installing under a temporary path. It uses a disposable SQLite file and a launch
`PATH` without Python, uv, Java or the source toolchain, checks synthetic account
and privacy-setting persistence through upgrade, and checks uninstall keeps the
data file byte-for-byte. Failed checks retain their evidence directory.
The runner enables noninteractive Corepack bootstrap for a fresh harness profile.
CI repeats the native bundle check and isolated install → upgrade → uninstall
lifecycle on GitHub-hosted Windows x64 for pull requests, `main`, and published releases.

## The database

**One SQLite file.** `MIDINERO_DATABASE_URL` names it; unset, it is
`midinero.db` beside the checkout. There is no server to start and nothing to
provision — see [`docs/database.md`](docs/database.md).

```sh
make migrate                # create or bring the file to head
make dev                    # migrate, then backend :8000 + frontend :5173
make demo-db                # a fictional household in demo/ (see The desktop app)
make dev-down               # stop the dev servers
```

Open <http://127.0.0.1:5173> for live frontend reload.

Resetting a database is deleting its file. Every test path uses a **disposable**
one the runner creates and deletes, and cannot open anything else:
`scripts/disposable_db.py` refuses a target that is not named `*.test.db`, so
your own `midinero.db` can never be the thing a test empties.

## The container image

The `Dockerfile` builds a single image: one uvicorn serving the API, the built
frontend, the MS Money import and the chat agent, on one port. Everything in it
is resolved from the committed lockfiles (`uv sync --frozen`,
`pnpm install --frozen-lockfile`) and every base image is pinned by digest, so
the same commit produces an image with the same contents.

The workflow definitions live under `.github/workflows/`. Use `make all` on
macOS for the local gates, or the shared command above on either native host.
Run `actionlint` from the checkout root to validate the workflow definitions.

CI builds and checks the Linux amd64 container in parallel with the supply-chain,
application, browser and native desktop gates. Linux runs on GitHub-hosted
Ubuntu. The [native desktop workflow](.github/workflows/native-build.yml) uses
GitHub-hosted macOS ARM64 and Windows x64 runners. Windows runs backend and
sandbox tests, frontend and Electron checkout tests, and bundle and installer
checks as independent jobs. Linux runs desktop source lint, format and type checks.

Each push to `main` publishes the checked image to
`ghcr.io/<owner>/<repository>:main` and `:<commit-sha>`, after all CI gates pass.
The workflow summary records the registry digest for pinning and rollback.

A [version tag](#github-releases) runs the full CI gates for the release commit,
then pushes the checked image to `ghcr.io/<owner>/<repository>:<release-tag>`
and `:<commit-sha>`. The version tag is available in GHCR before the draft is
published. Pull requests build and check the image. The moving `main` tag
advances from `main` branch builds.

The draft gets `container-linux-amd64.tar.gz`, its `.sha256` sidecar, and
`container-image.txt`. The text file records the commit and registry digest,
with pull and offline-load commands. Prefer the digest when running a release.
The workflow uses `GITHUB_TOKEN` for the registry push and release upload.
GHCR visibility is managed in the package settings. Private packages require
authentication to pull.

The image is checked for secret-bearing files/environment before publication,
then boots against a disposable SQLite file to verify migrations, API health
and the built SPA. Publishing does not deploy a server or expose a port.

For a local build:

```sh
make image                          # docker build -t midinero:dev .
make image IMAGE=midinero:2026-08-30
```

Run it against a database it can reach:

```sh
docker run --rm -p 127.0.0.1:8000:8000 \
  -e MIDINERO_BIND_BEYOND_LOOPBACK=1 \
  -e MIDINERO_DATABASE_URL=sqlite+aiosqlite:////data/midinero.db \
  -v "$PWD/data:/data" \
  --read-only --tmpfs /tmp \
  midinero:dev
```

The image stores an owned Codex profile under `/data/codex`, so the `/data`
mount preserves both the SQLite database and a device sign-in across container
restarts. Custom endpoint tokens are stored under `/data/provider_tokens`.
The mounted directory must be writable by the container process.
Expose the Settings sign-in route only behind the same trusted perimeter as
the rest of this unauthenticated app; whoever receives a device code can choose
the account used by the server.

`MIDINERO_BIND_BEYOND_LOOPBACK=1` is not boilerplate. The image binds `0.0.0.0`
inside its network namespace, an unidentified request is `Admin`, and the app
**refuses to start** on that combination unless something says out loud that
there is a perimeter in front of it — here, publishing the port on `127.0.0.1`
rather than on every interface of the host. See
[§ _Roles, and where the perimeter is_](#roles-and-where-the-perimeter-is).

The database is a file, so it needs a volume; `/app` stays read-only.

`--read-only` is not a flourish: nothing under `/app` is written at runtime. The
decoder is compiled into the image, bytecode writing is off, and an import
stages its upload and dumped CSVs in a `TemporaryDirectory` under `/tmp`, which
is why `--tmpfs /tmp` is the one writable thing it needs. The container runs as
a non-root user (`midinero`, uid 10001), and Docker's healthcheck polls
`/health`, which already reports database reachability.

Configuration is entirely environment. Nothing inside the image is edited to
run it, no secret is baked into a layer, and there is no `.env` in it — the
full list of variables is in `.env.example` and
[`docs/architecture.md`](docs/architecture.md) § _Configuration_.

**Migrations run in the entrypoint, before the app serves anything.**
`python -m app.migrate` upgrades the SQLite file; run one application process
per database file. Set `MIDINERO_MIGRATE_ON_START=0` to
hand that job back to an operator — the question does not go away, because the
app refuses to serve against a database that is not at this build's revision, in
either direction.

**`MIDINERO_TEST_MODE` is never set by the image and is unsupported in a
deployment.** It mounts the gated `/test-support` router for Playwright browser tests
that run against a disposable database.

### Container MCP server (#0480)

As an Admin in the container's web UI, open **Settings → General → MCP client
access** and click **Generate token**. MCP is available by default in the
container and requires a token before clients can connect. Copy the bearer token
while Settings displays it, then add it to your client's secret configuration.
Settings shows the token only when it issues it. **Regenerate token** replaces
it immediately. Update your clients and reconnect with new sessions.

For deployments upgrading from a mounted token, remove the old mount and
`MIDINERO_MCP_TOKEN_FILE` from the deployment, then generate a token in Settings
and update every client. The old token stops authenticating on upgrade.
`MIDINERO_MCP_ENABLED=0` is an optional startup kill switch that removes the
transport and Settings controls even if the database has a token. Ordinary
setup and rotation take effect from Settings immediately.

A SQLite backup includes the verifier. Restoring an older backup can restore
its previous credential. Keep MCP behind the perimeter while restoring, and
regenerate the token from Settings before exposing the restored server again.

In the MCP client, select **Streamable HTTP** and set the URL to
`http://127.0.0.1:8000/mcp` for the loopback example above. Configure the
client to send `Authorization: Bearer <token>` on every request using its secret
configuration. Browser-origin requests are refused. The server uses a pre-shared
bearer, so the client must support custom authorization headers and stateful
Streamable HTTP, including streamed responses. Hosted clients that require OAuth
discovery or browser sign-in need a different integration.

For remote access, terminate TLS at a trusted proxy, restrict access to the
intended clients, and prevent direct access to the upstream port. If exposing a
separate MCP hostname, proxy only the exact `/mcp` path and keep the browser/API
on its existing private perimeter. Preserve the Authorization and MCP headers,
disable response buffering for SSE, and allow more than two minutes for a
tool-call stream. Strip inbound identity headers and inject the authoritative
identity if your proxy asserts roles. Keep authorization headers out of proxy
logs and URLs. The MCP credential grants access to financial data through the
tool catalog. Share it only with clients you trust to handle that data.

A financial write requires form elicitation in the connected client. Review the
entire proposed change there before accepting. A client without that capability
can still read. Midinero relies on the trusted client's confirmation report as
its signal to proceed. Read the [MCP tool and approval contract](docs/ai-chat.md#container-mcp-0480)
for roles, workspace lifetime and tool availability. See the
[MCP Streamable HTTP specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)
for transport requirements.

Open Midinero tabs and windows refresh after a committed change from MCP, chat,
the browser, an import or background work. Keep `/api/live-updates` on the
ordinary browser/API perimeter and allow SSE responses to stream through its
proxy. See the [live update contract](docs/architecture.md#live-updates-across-clients-0480).

## Roles, and where the perimeter is

The browser API has **no user model**. Its ordinary container and checkout
access relies on the deployment perimeter and **authorization**: a request carrying `X-Tailscale-User-LoginName` resolves to a
role, and a request carrying none resolves to the anonymous role, which is
`Admin` by default. Local `make dev`, `pytest` and the e2e suite send no such
header and get full Admin capability with nothing configured.

**The perimeter is the loopback interface.** Every way this repository starts
the app binds `127.0.0.1`, and that — not the header — is what makes an
unidentified `Admin` request safe. The header path still works for anyone who
puts a reverse proxy in front of the app, but it is not a supported deployment
here and nothing in the product depends on it. A proxy that forwards inbound
`X-Tailscale-*` without stripping them first turns the header from "the proxy
said so" into "somebody typed it".

**A bind beyond loopback is a decision, and the app makes you take it.**
`MIDINERO_HOST` defaults to `127.0.0.1`. Set it to anything that is not a
loopback address and the app refuses to start while an unidentified request
would be `Admin`. Two ways forward, and they are different statements:

```sh
MIDINERO_IDENTITY_ANONYMOUS_ROLE=ReadOnly   # nobody unidentified can write
MIDINERO_BIND_BEYOND_LOOPBACK=1             # something in front of me is the perimeter
```

The second is an assertion about your network, so the app cannot check it; it
logs a warning naming the bind at every boot and Settings › System shows the
same. The first needs no acknowledgement because it removes the capability
rather than the exposure. See
[`docs/architecture.md`](docs/architecture.md) § _Single-user, no auth_.

Roles themselves are environment-only, because a role map a request could
rewrite would be decorative:

```sh
MIDINERO_IDENTITY_ROLES=you@example.com=Admin, guest@example.com=ReadOnly
MIDINERO_IDENTITY_DEFAULT_ROLE=ReadOnly     # an identified login the map forgot
MIDINERO_IDENTITY_ANONYMOUS_ROLE=Admin      # a request with no login header
```

The two defaults fail in opposite directions deliberately: a forgotten map entry
costs somebody their write access, while a request with no identity keeps full
Admin. Setting `MIDINERO_IDENTITY_ANONYMOUS_ROLE=ReadOnly` flips the second one,
shown in the title bar as `Anon ReadOnly`. It applies to local development too,
so a machine that runs `make dev` loses its write access with it.

## Decisions recorded

- Single-user web app; **no auth/user model** — but **authorization** over
  proxy-asserted identity, with an Admin and a ReadOnly role (#0183). The
  perimeter is the loopback interface, and binding past it is a decision the app
  makes you take (#0307).
- Money stored as integer minor units in SQLite (#0302), handled in Python
  `Decimal` — never floats.
- Vulnerability source is **OSV.dev** (`uv audit` + `osv-scanner`).
- **7-day release cooldown** is a hard CI gate on both sides; CVE patches
  bypass via the allowlist.
- Checksum/hash pinning is native to `uv.lock` and `pnpm-lock.yaml`; both are
  committed (see `docs/supply-chain.md`).
- Update bot (Renovate/Dependabot) is **deferred** — see `docs/supply-chain.md`.

## Safety

Never leak an MS Money password through argv, logs, output, or commits. Keep
personal financial data local, and never publish it externally without the
user's explicit request.

Dependency checks: run `make supply-chain` (also included in `make check`).
Opt in to the committed pre-push gate with `make install-hooks`; existing hook
setups are preserved. See [supply-chain checks](docs/supply-chain.md).
