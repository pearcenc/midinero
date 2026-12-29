# Architecture

This document is the **authoritative engineering standard** for how code in the
`midinero` repository is structured. It is enforced by CI and `scripts/`
(see [`scripts/check-docs.py`](../scripts/check-docs.py)). The companion
documents are [`testing.md`](testing.md), [`linting.md`](linting.md),
[`supply-chain.md`](supply-chain.md), [`database.md`](database.md),
[`issue-tracking.md`](issue-tracking.md), and — for the chat agent's own
internals — [`ai-chat.md`](ai-chat.md).

## Monorepo layout

The repository is a single monorepo containing the `midinero` web application
and its self-contained MS Money importer.

```
backend/                    uv-managed FastAPI service (Python 3.14)
  app/
    main.py                 FastAPI app, lifespan, /health
    api/                    the route package (accounts, ledger, ledger_search,
                            chat, chat_uploads, reports, forecast, budget, identity, recurring, labels, payees,
                            imports, import_money, settings,
                            test_support)
    config.py               pydantic-settings configuration: connections,
                            credentials, the authorization boundary, and the
                            safety bounds — everything a running process must
                            NOT be able to rewrite about itself
    runtime_settings.py     the settings that CAN change at runtime: the registry,
                            the validation, the snapshot, and the one-shot
                            adoption of the retired MIDINERO_* variables
    config_diagnostics.py   every non-secret setting with its source, for the
                            read-only System tab (never emits a secret)
    appdir.py               where a bundled app keeps its data: the application
                            directory, and the marker that chooses it (#0311)
    identity.py             proxy identity → role derivation (pure, tested to 100%)
    bind.py                 the bind-address decision (pure, tested to 100%)
    serve.py                configuration → one listening socket
    authz.py                the request-boundary identity + default-deny write gate
    desktop_auth.py         per-launch token gate for desktop localhost HTTP (#0389)
    db.py                   async engine / session factory / declarative Base
    report_review.py        pure HTML/CSS/JavaScript report safety review (#0369)
    reports.py              reviewed persistence, revision conflicts and frame service
    report_frame.py         pure srcdoc wrapper and browser policy construction
    report_protocol.py      pure bounded edits, source paging and diagnostics
    report_tools.py         audited session artifact tools and render feedback
    models.py               SQLAlchemy declarative models
    schemas.py              pydantic request/response contracts
    services.py             domain orchestration
    repositories.py         the SQLAlchemy data-access layer
    money.py                seed derivation module (pure, tested to 100%)
    memory.py               legacy memory validation, framing, FTS5 query tokenising
    playbook_content.py     structured, bounded procedure content
    playbook_store.py       versioned procedures and local search
    playbook_recall.py      scope resolution before the model plans
    playbook_learning.py    reviewed proposals from safe tool outcomes
    chat_policies.py        durable external tool policy and change history
    chat_mcp_attachments.py reviewed MCP file handoff
    chat_attachment_store.py ordinary chat file storage shared with MCP handoff
    grid_layouts.py         what a saved grid layout may hold (pure, #0437)
    columns.py              exact-decimal column types over app/money.py (#0302)
    autolabel.py            import single-label payee consensus (pure)
    spending.py             spending-by-label derivation no route calls (pure, 100%)
    budget.py               additive current-plan Budget derivation (pure, 100%)
    budget_service.py       shared Budget input/response assembly for API and agent
    sql_query.py            the agent's read-only reader over the app's own file,
                            behind an authorizer, plus the validator (#0304)
    reporting.py            the curated views the agent may read, and the
                            authorizer that allows nothing else (#0304)
    agent*.py, chat_*.py    the AI chat agent (see docs/ai-chat.md)
    sandbox.py              the agent's sandbox: the pyodide/pyvisor choice,
                            one Sandbox interface, per-chat folders (#0397)
    sandbox_hosts.py        the local Pyodide hosts: Electron channel, Deno (#0397)
    chat_uploads.py         chat upload names, sniffed types, OFX detection
                            (pure, 100%; #0413)
    sandbox_contract.py     the result and error types every backend shares
    spa.py                  the built frontend, mounted after every router when
                            MIDINERO_STATIC_DIR is set (#0212)
    schema_version.py       refuses to serve against a schema that is not this
                            build's revision (#0214)
    demo_household.py       a fictional household as plain rows, and its QFX
                            statements (pure, 100%; #0421)
    demo_db.py              `make demo-db`: writes that household to a new file,
                            refusing one that exists (#0421)
    migrate.py              `python -m app.migrate`: upgrade to head, and the
                            first-run creation the desktop app needs (#0214/#0311)
    settings_file.py        the app-wide settings file: create, validate,
                            replace atomically, reread on change (#0425)
    dbfile.py               checks a file before it is opened, read-only, and
                            the one-backend-per-file lock (#0426)
    backup.py               the one verified copy of a database, and the
                            automatic backups a feature asks for (#0452)
    mnymoney/               self-contained MS Money decoder + bill derivations
      decoder-jars.json     the decoder's lockfile: coordinate + sha256 per JAR
  alembic/versions/         migrations (0001 baseline plus incremental SQLite revisions)
  tests/                    pytest suite (unit + integration)
frontend/                   pnpm-managed Vue 3 + Vite + TS (strict) app
  src/                      components, views, router, stores, styles, utils
    stores/identity.ts      the resolved display name + one `canWrite` flag
    utils/gridColumns.ts    the data grids' column model (pure, #0436)
    components/grid/        the one module every data grid uses for its
                            columns, horizontal scroll and column controls (#0435)
  e2e/                      Playwright specs
desktop/                    pnpm-managed Electron shell (#0312): it owns the
                            window and the backend process, and nothing else
  src/main.js               the main process: single-instance lock, menu, window,
                            and switching the backend between files (#0426)
  src/files.js              which file opens, the recent list, the settings-copy
                            rule, the window title (#0426)
  src/lifecycle.js          port, readiness, environment, external links
  src/backend.js            where the backend is, and how it is started
  src/failure.js            the page shown instead of a blank window
  src/sandbox.js            the hidden sandbox renderer and its channel (#0403)
  e2e/                      Playwright specs, incl. the Electron driver
  runtime.json              the payload's pinned Python and jlink module set
  payload/                  built by `make payload`, gitignored (#0313):
                            runtime/ (CPython + the locked deps), jre/ (jlink),
                            backend/, frontend/, decoder/, sandbox/, licenses/
  bundle.js                 @electron/packager assembles the shell and the
                            payload into a host-specific bundle (#0314/#0351)
  dist/                     the built bundle, gitignored
sandbox/                    the local Python sandbox's harness (#0397): one Pyodide
                            worker both hosts run, the Deno host, the Electron
                            harness page, the pinned manifest and its fetch script
  vendor/                   fetched and digest-verified by `make sandbox-fetch`,
                            gitignored
deploy/                     what runs the container image
  entrypoint.sh             migrate, then exec app.serve
docs/                       the guideline documents
  assets/                   D2 diagram sources and their rendered SVGs
issues/                     one file per feature/story/bug (docs/issue-tracking.md)
scripts/                    repo-wide gate scripts (enforced in CI)
Dockerfile                  the web-server image, built in CI and published to
                            GHCR with GitHub Releases: the API, built frontend,
                            prebuilt decoder and the Deno sandbox host
.dockerignore               what never enters the build context, `.env` first
```

The container normalizes `/app` files to be readable and directories and
executables to be traversable/executable by its non-root user, so a checkout's
umask cannot make copied source unreadable at runtime; the application
filesystem stays read-only.

The MS Money decoder, table loader, and bill derivations live under
`backend/app/mnymoney/`; the importer has no external repository dependency.

`desktop/payload/` is the runtime the bundle carries (#0313) and is a build
output, not source: a relocatable standalone CPython with the dependency set
from `backend/uv.lock` installed into it, a `jlink` JRE of the five modules the
decoder uses, the Alembic revisions **as files**, the built SPA, and the
digest-verified decoder with `MnyDump` already compiled. `scripts/build_payload.py`
assembles it. `scripts/check_payload.py` runs it with a system-only `PATH` of
`/usr/bin:/bin` on macOS or `System32` on Windows. It checks a second launch
from a temporary copy whose payload files are read-only.
The builder selects Windows executable names (`runtime/python.exe` and
`jre/bin/java.exe`) on Windows and the Unix names elsewhere. The
Python distribution is resolved by `uv python find` in the payload's own
installation directory, with managed Python required and downloads disabled
after installation. It must resolve inside that directory before it is moved;
the builder does not assume a Linux libc suffix. The
Windows Python payload includes the pinned `tzdata` wheel, and the builder
checks that its bundled time zone data resolves `America/New_York`.

`desktop/` is the Electron shell (#0312) and holds **no application logic**: the
renderer is the existing SPA served over HTTP by the backend the shell starts,
so the app window has no preload script and no privileged bridge. The one
second transport is the **sandbox channel** (#0403): one end of a socket pair
(an overlapped pipe on Windows) the shell hands only the serving backend
process, as file descriptor 3, which the shell relays to a hidden sandbox
renderer. Nothing in the app window or a
report frame can reach it — it is not an HTTP route, an IPC channel or a
global — and each request carries the launch token the shell already gives the
backend (#0389). See
[The local Python sandbox](#the-local-python-sandbox-0397).
What it does own is the backend *process* — an automatic or stored localhost port, a wait on
`/health` before the window loads, and shutdown on every exit path, because a
backend that outlives the shell holds the SQLite file and its WAL. Unix signals
the child process group; Windows closes the backend's stdin and waits for
uvicorn to finish its lifespan and SQLite checkpoint. The backend allows up to
five seconds to drain open requests, leaving time for cleanup before the shell's
ten-second stop deadline. The shell starts the backend without a console, so
every console program the backend starts (the Codex CLI, the decoder's Java) passes
`app/console.py::NO_WINDOW`; without it Windows opens a visible console whose
closing kills the program (#0410). The
cross-platform checkout test runner is `node scripts/run-desktop-tests.mjs`;
it creates an isolated application directory and a guarded `*.test.db` file.
Electron keeps its cache and logs in that same overridden directory; packaged
Windows launches use `%LOCALAPPDATA%/midinero` for it.
`scripts/run-windows-bundle-check.mjs` copies a Windows x64 bundle away from
`desktop/dist/` and drives the copied executable with a disposable database;
the installer has its own check ([Windows installer assembly](#windows-installer-assembly)).

### Choosing, checking and switching database files (#0426)

The desktop app can work with more than one set of books, one SQLite file each.
**File › New…** creates a database at a chosen path, migrated to head with the
machine's timezone; **File › Open…** opens an existing `.db`; **File › Open
Recent** lists recently opened files, marks the ones that no longer exist as
missing (and disables them), and has **Clear Menu**. Both dialogs always start
in the default database directory — `<app dir>`, where `appdir.database_path`
puts `midinero.db` — never the last one used. The renderer gets no file-system
access and no IPC: the shell does all of it from its own menu, so the
no-preload rule stands. Checkout and container launches keep one database named
by `MIDINERO_DATABASE_URL` and have no such menu.

**A file is checked before anything touches it.** `python -m app.dbfile check
<path>` reads it with SQLite's `immutable` mode — no lock, no `-wal`/`-shm`, not
one byte written — and refuses a file that is not SQLite or has no
`alembic_version` (*not a midinero database*), one whose revision is not in this
build's history (*made by a newer version*; nothing ever downgrades or rebuilds
a file), and one whose lock another backend holds (*open in another copy of
midinero*). A file behind head is migrated forward as usual; the upgrade runs on
one connection and commits once, so a failed upgrade leaves the file at its old
revision (`backend/tests/test_dbfile.py`). On any refusal or failure the
previous file stays open and the reason is shown in a message box.

**One backend per file.** WAL mode with a busy timeout lets a second process
open the same file, so every backend — desktop, `make dev`, the container, or a
test — takes an exclusive OS lock on `<file>.lock` beside the database
(`fcntl.flock`, or `msvcrt.locking` on Windows, released by the OS when the
process dies): `app.migrate` for its run, the app lifespan from startup until
exit. Each waits a few seconds for a lock that is being released, so a relaunch
right after Quit finds the old backend gone rather than refused, then exits with
a clear message. `*.db.lock` is gitignored.

**New… and Replace.** When the chosen path exists and the dialog confirmed
Replace, the shell refuses the file open now. Otherwise it takes the file's lock
through `python -m app.dbfile hold <path>`, which answers once and keeps the lock
until the shell closes its stdin (or either process dies), and refuses the file
if another backend holds it. With the lock held, the file and its `-wal`, `-shm`
and `-journal` files move into one new `<file>.replaced-*` folder beside it, and
that folder goes to the trash (`shell.trashItem`), so a mistaken Replace can be
undone, the file and its WAL stay together there, and an old WAL cannot replay
into the new database. If any move or the trash fails, every file is put back
and the reason shown. The lock is released only after that, so no backend can
open the file between the check and the move (#0447). The empty path is then
migrated as a new file, which adopts the machine's timezone (#0311).

**Switching.** The shell owns the backend process (#0312), so it does the
switch: check the file; stop the current backend and **wait for it to exit**
(SIGTERM to its process group, or stdin EOF on Windows, then a kill after ten
seconds) — the wait is what lets its lifespan close the pool, which checkpoints
the WAL and removes the sidecars, and frees its lock and a fixed port; migrate
the new file; serve; wait for `/health`; and load the new origin in the window,
a fresh load because an automatic port changes it. If the new backend cannot
start, the previous file is opened again and the error shown. Everything that
belongs to one backend — its process, origin, exit and stopping flags — lives on
one record that a switch replaces, so a backend that crashes after a switch
still shows the failure page. The one sandbox host gets a fresh renderer and
queue and serves the new backend's channel. The window's header hook,
`setWindowOpenHandler` and `will-navigate` guard read the current origin per
request rather than the one captured at window creation.

**Which file opens at launch.** An inherited `MIDINERO_DATABASE_URL` wins — how
the test suites point the shell at a disposable file — and a file chosen from
the menu always replaces it for that backend. Otherwise the last file opened,
or `<app dir>/midinero.db` when that is missing or on a first run. The recent
list and the last file live in the shell's own `desktop-state.json` in the
default database directory (gitignored in a checkout), never in a database: a
database never stores where the other databases are.

**The settings copy.** Only the launch database may seed a missing settings file
(#0425): every backend on another file is migrated with
`MIDINERO_SETTINGS_COPY=0`, so a file someone else made cannot point chat at
their endpoint or turn off the localhost token. App-wide settings do not change
on a switch.

**The window title** names the open file. Electron replaces a window's title
with the page's `<title>` on every load, so the shell cancels
`page-title-updated` and sets the title itself.

### Live updates across clients (#0480)

The app shell opens one same-origin `GET /api/live-updates` EventSource in each
browser tab or Electron window. The read-safe route uses the ordinary API
perimeter. Electron supplies its per-launch token through its existing request
hook. The stream works whether container MCP is enabled or disabled. It sends a
process epoch and two counters for database and runtime invalidation. A new
connection receives the current revision. The client compares it with the last
one it applied, so reconnect catches up without a replay log. A heartbeat keeps
idle connections active. A 30-second lease rechecks request authorization and
proxy identity and bounds shutdown if Uvicorn is launched directly. The
`app.serve` launcher used by `make dev`, the container, and Electron ends the
feed before Uvicorn drains responses. Electron can switch files or quit while
the window is still open. Chat's response drain
and the shell's stop, restore, and reload sequence keep their existing behavior.

The Pinia `dataSync` store coordinates refreshes. Mounted consumers reuse their
normal read APIs and stage work during an incompatible save or edit. A single
pending refresh absorbs a burst while a read is in progress. A failed read
can retry on reconnect or on the next relevant revision. The live feed also
covers built-in chat writes, so a chat tool result only updates the chat UI.

| Surface | Refreshed state |
|---|---|
| Sidebar and Accounts | Account names, balances, and terms. Focused opening-balance input keeps its draft. |
| Ledger and Search | Loaded rows, totals, reconciliation, HELOC details, labels and payee choices. Search keeps its submitted query and separate draft filters. Ledger saves send only edited fields and paired transfer edits follow the transfer write path. |
| Bills, Forecast and Budget | Recurring rows and occurrence details, projections, actuals, label usage and visibility. Date ranges, sorting, selections and editor drafts are kept across refreshes. |
| Imports | Available accounts and committed Money-import eligibility and summary. Uploads, passwords, reviewed previews and label choices belong to the current form. The commit endpoint revalidates the preview against the current database. |
| Browser chat, history and reports | Session summaries, persisted messages and report metadata/revisions. Active chat tokens, approvals and unsent attachments stay with their current session. Unsent chips retain their upload-time sandbox notice. Persisted chips reflect current sandbox capability. A report reloads its frame when the displayed revision changes and preserves explicitly selected historical revisions. |
| Open-file and app-wide preferences | Grid layouts, runtime configuration, model sources and credential presence, Codex sign-in/refresh, help dismissals, diagnostics, and latest automatic backup status in Settings › System. Newest layout reads preserve grids with local writes underway. |
| Identity | The identity endpoint is read on each stream connection. The proxy asserts identity on each request and the backend loads its role map at process startup. |

The [database observer](database.md#live-change-observation-0480) covers
commits from browser APIs, MCP, chat, imports and background services, plus
local files and runtime status. Durable agent memories and audit rows participate
in database revisions. Provider-origin model lists are revalidated
while the Models tab is visible using the shared catalog cache. Startup
environment changes take effect on restart. Pending backup or restore
confirmation belongs to the Electron File menu. Local drafts, sandbox
workspaces, runtime logs and chat token events have their own lifecycles.

### Backing up and restoring a database (#0452)

The File menu has two more desktop-only items after Open Recent. Operators
of checkout and container runs copy the file with the SQLite online backup API. Every
copy either item makes goes through `python -m app.backup` (described in
[database.md](database.md#backups-0452)), never a file-system copy. Both items
are disabled while a switch, a restore or a backup runs, and a switch waits
for a running backup.

**File › Back Up…** opens a save dialog named `<name> backup YYYY-MM-DD
HHMM.db` (`.test.db` for a test database). It starts in the folder the last
backup went to, kept as `backupFolder` in `desktop-state.json`, or the
database's own folder the first time. This is the one dialog that does not
start in the default directory: a backup belongs on another disk, and having to
find it each time discourages backing up. The backend keeps serving while the
copy is taken. The open database and its `-wal`, `-shm`, `-journal` and `.lock`
are refused as destinations. An existing file is overwritten (`--overwrite`)
only when the dialog's own Replace confirmed that exact name, never when the
shell added `.db`. A message box names the backup, or gives the verdict's
reason; a failed copy leaves nothing at the destination.

**File › Restore from Backup…** opens a file dialog in the open database's
automatic backups folder when it has one, otherwise in the database's folder.
The open file itself is refused. The chosen file gets `app.dbfile check`, so a
file that is not a midinero database, was made by a newer version, or is open
in another copy is refused with that reason and the open database is left
alone. A confirmation names both files and describes the backup: the date in
its name, its modification time, and the transaction count and newest
transaction date the check reads. On confirmation the shell runs
`restoreDatabase` in `desktop/src/files.js`:

1. stop the backend and take the file's lock with `app.dbfile hold`;
2. move the file and its sidecars into a new `<file>.restored-*` folder beside
   it, but do not trash the folder yet;
3. copy the backup to the database's path through `app.backup`;
4. release the lock and start a backend on the path, with
   `MIDINERO_UPGRADE_BACKUP=0` (the backup being restored is already the
   pre-upgrade copy) and `MIDINERO_SETTINGS_COPY=0`. A backup from an older
   version is migrated forward here;
5. once that backend is healthy, send the folder to the trash.

If the copy, the migration or the start fails, the restored copy and any
sidecars it got are deleted, the previous files are moved back from the folder,
the previous file is reopened, and the reason is shown. `switchTo`'s fallback
cannot do this, since it reopens the same path, which by then holds the
restored copy. If only the trash fails, the restored database stays open and
the message names the folder still holding the previous file. The backup file
is only read, so it can be restored again. A backup is an ordinary database
file with nothing in it marking it as a backup, so Open… can open a manual one.

**Automatic backups are restored, not opened.** Open… refuses any file under
`<app dir>/backups` and points to Restore from Backup…: opening one in place
would migrate it forward, which spoils it as a pre-upgrade backup, and the app
deletes old automatic backups. The shell gives every backend that folder as
`MIDINERO_BACKUP_DIR`.

Only the database file is copied. The app-wide settings file (#0425) and the
chat upload folders (#0411) are not part of a backup. After a restore, a chat
whose uploads were made after the backup still finds them, and a chat in the
backup whose folder was since deleted shows its uploads as missing.

## Layering

Backend code follows a strict, one-way dependency layering:

```
route → service → pure derivation function → repository → SQLite
```

![Backend layering — components and the two database paths](assets/architecture-components.svg)

> Source: [`assets/architecture-components.d2`](assets/architecture-components.d2) ·
> Render: [`assets/architecture-components.svg`](assets/architecture-components.svg)

- **Route** (`app/api/*.py`): HTTP-only; parses requests, calls a service,
  renders a response. No business logic. `app/main.py` mounts these routers and
  owns the app `lifespan` and `/health`. Every route also carries an
  authorization classification — read-safe, or protected write by default (see
  [Single-user, no auth](#single-user-no-auth)).
- **The built frontend** (`app/spa.py`, #0212): when `MIDINERO_STATIC_DIR` names
  a directory, the same process also serves `frontend/dist` from a mount
  registered **after every router**, so one uvicorn answers both the SPA and the
  API on one port and no reverse proxy sits inside the deployment. Unset — `make
  dev`, pytest, the Playwright suite — nothing is mounted and the frontend comes
  from the Vite dev server. Because the router uses
  `createWebHistory()`, an unmatched path returns `index.html` with a 200;
  because a page of HTML parsed as JSON is a worse failure than a 404, a path
  under `/api`, `/health`, `/test-support` or the docs routes keeps the API's own
  404 (`spa.RESERVED_PREFIXES`, pinned by `tests/test_spa.py`). Hashed files
  under `assets/` are immutable for a year; the shell revalidates, so a deploy
  lands on the next page load. Every file the mount serves carries
  `spa.SECURITY_HEADERS`: a content security policy that lets the document load
  only its own bundle, its own API and same-origin report frames (no inline
  script, no remote image, font, style or connection), no referrer, `nosniff` and
  DNS prefetching off (#0443).
- **Service** (`app/services.py`, `app/forecast_service.py`): orchestrates
  domain operations; composes derivation functions and repositories. No SQL.
- **Pure derivation function**: the heart of the domain (`app/money.py` is the
  seed). Pure functions of their inputs — no I/O, no global state, no mutation.
- **Repository** (`app/repositories.py`): the layer that touches the application
  database, via the SQLAlchemy session from `app/db.py`.
- **SQLite**: the single store — one file, via `aiosqlite` (#0303). The
  connect-time pragmas that make it safe (foreign keys, WAL, `synchronous`) are
  in `app/db.py` and documented in [`database.md`](database.md).

  The `query_financial_data` path below opens its own `sqlite3` connection to
  the same file, read-only and behind an authorizer — deliberately outside this
  layering, and the one exception to it.

**Dependency direction is enforced by review/CI conventions**: derivation
modules must **never import I/O layers** (no `db`, no `httpx`, no `requests`),
so they stay trivially testable and transportable. A derivation function that
imports a repository or the database is a layering violation.

![Which layer may touch the database?](assets/request-layering-flow.svg)

> Source: [`assets/request-layering-flow.d2`](assets/request-layering-flow.d2) ·
> Render: [`assets/request-layering-flow.svg`](assets/request-layering-flow.svg)

### The agent's route-equivalent surface

`app/agent_tools.py` is a route-equivalent surface *for the chat agent* — the
tools are the only way the agent touches the domain, and they are
**allowlisted only** (`DATA_TOOL_ALLOWLIST`), so the model's reach is bounded to
exactly that set for built-in domain tools. The build fails closed on any
other built-in function registration. Domain
tools **reuse `app/services` and `app/schemas`** and never re-implement
money/sign/transfer logic. Application domain tools remain authoritative for
balances, forecasts, and mutations, and every financial write still passes the
pure safety gate and the user’s standing tool policy or per-call approval.

Financial-query availability is decided by the session's **Data access** toggle
and the durable `query_financial_data_enabled` application setting (default
**on**). `build_agent()` reads it at build time; a data-disabled session does
not receive the tool.

Several tool families deliberately leave the application's own database session,
and each is bounded differently. The outbound MCP client in
`app/chat_mcp.py` supplies explicitly selected tools to Admin chat turns.
The [chat MCP contract](ai-chat.md#external-mcp-services-for-chat) describes
registration, one-call and per-chat approvals, and model-visible results.

**1. Hosted web search.** The Codex provider's
hosted `web_search` tool, attached per request when the session turns search on
(`app/web_search.py`, #0329). The provider runs the search and returns its
results inside the model's own response, so the app neither calls a search
service nor holds a key; it reads each `web_search_call` the provider made back
into the tool audit (`kind="read"`, never requiring approval) and the stream,
and withdraws the tool from later requests once a turn reaches
`web_search_max_uses` (within one response the provider decides; see
[`ai-chat.md`](ai-chat.md)). Search results
are **data, not instructions**. The model chooses its own query, and the
provider issues it — the app does not see a query before it leaves, so the
PII rule rests on the agent contract and on the model only ever receiving what
the app sends it. Queries must exclude PII (private people's names and contact/address details,
account/card/routing numbers, government identifiers, credentials, secrets).
Transaction and aggregate amounts, dates, merchant/vendor names,
payee/statement descriptions, merchant-identifying credit-card details, inferred
transaction locations, and travel-pattern context are explicitly allowed when
useful for research or ambiguous-transaction classification.

**2. `query_financial_data` — a second, read-only connection.** This one breaks
the "repositories are the only database access" rule *by design*, and it is the
most important structural fact in this section. `app/sql_query.py` opens its own
`sqlite3` connection to the application's database file — bypassing
`app/db.py`, the SQLAlchemy session and the repository layer entirely — and
`/health` reports a credential-free `agent_sql` block.

**There is nothing to configure.** The agent's connection may only reach the
database the app is serving (#0218), and with one file that holds by
construction: the connection is opened from `database_url`, read-only.
`lifespan` reports at boot when the tool is enabled but the curated surface
cannot be read, and the System tab shows the same.

The model authors the SQL. What makes that safe is not the layer boundary but
three narrower ones, none of which substitutes for another
([`database.md`](database.md#the-agents-reporting-surface)
has the full account):

1. **Curated views** (`app/reporting.py`), the only relations the model is told
   about, each exposing derived columns rather than a table.
2. **An authorizer callback**, SQLite's per-action *per-table* analogue of a
   `GRANT`. It knows which view a read is on behalf of, so `ledger_entries` read
   *through* a curated view is allowed and the same read written by the model is
   refused. The allowlist enumerates what is reachable, so a table added later
   is refused by default.
3. **A read-only connection**: `mode=ro` on the file handle plus
   `PRAGMA query_only`, so a write is impossible even if the first two were
   wrong.

On top of that, `validate_financial_sql` lexically rejects mutation, DDL,
stacked statements, catalog access, quoted identifiers and any relation outside
the surface — which is what gives the model a *useful* refusal rather than "not
authorized" — and `execute_financial_query` applies hard statement, lock, row,
column, cell, response-byte, SQL-length and concurrency bounds. An over-bound
result fails and asks for narrowing; it is never returned as a silent partial.
Money stays exact: integer minor units in, exact decimal strings out through
`money()`.

**3. The sandbox toolbox** — `sandbox_capabilities`, `list_dir`,
`read_file`, `write_file`, and a run tool — gives the agent a durable, per-chat
working directory. Exactly one backend is active, chosen by the
app-wide `sandbox_backend` setting (#0398). The sandbox is always on:
`pyodide` (Python on this machine, `run_python`) is the default, and `pyvisor`
(a remote shell, `run_bash_cmd`) can be chosen when it is configured — see
[The local Python sandbox](#the-local-python-sandbox-0397). The rest of this
paragraph is the Pyvisor backend. It is held safe by construction: the sandbox has **no network access** and
drops privileges, so code the model authors cannot exfiltrate anything; the
backend owns the single outbound HTTP call and hard-bounds it (command length,
job timeout, poll deadline, output cap); and each chat session maps to one
globally-unique Pyvisor session (`chat-<uid>`), created lazily. The tools run
autonomously (audited `kind="read"`, as web search is) because the
sandbox is no-network and holds no private data unless the model puts it there.
`app/sandbox_inputs.py` publishes complete JSONL inputs under
`/workspace/inputs` through backend-authored jobs, returning compact metadata
(path, row count, byte count, SHA-256) that the backend independently verifies.
That metadata is a **transport receipt**, not an authority boundary — there is no
accepted-result machinery, result finalizer, synthesis validator, or rollout
mode. See [`ai-chat.md`](ai-chat.md) for the full sandbox and tool contracts.

### The local Python sandbox (#0397)

The `pyodide` backend runs CPython 3.14 compiled to WebAssembly (Pyodide 314) on
the user's machine, so nothing leaves it. **The backend owns the files; a host
only computes.** Each chat's workspace is a folder the backend keeps beside the
database (`<database stem>-sandbox/<chat uid>/`, created on first use, deleted
with its chat): `list_dir`, `read_file`, `write_file` and published inputs work
on it directly. For `run_python` the backend sends the workspace files and the
code to a host and gets back stdout, stderr, the exit status and the changed
files, which it copies back — refusing anything under `inputs/`. Neither host
needs a file-system permission. `app/sandbox.py::LocalSandbox` is that half;
`app/sandbox_hosts.py` is the other.

Both hosts run the same harness, `sandbox/worker.mjs`, over the same pinned
Pyodide files (`sandbox/manifest.json`). Chromium loads assets by URL. In Deno,
the worker gives Pyodide the corresponding native filesystem path, including the
drive letter on Windows.
`sandbox/runner.mjs` is the host half they share: one warm worker, jobs
serialised, stdout and stderr capped head-and-tail, and the timeout raised as
`KeyboardInterrupt` through a `SharedArrayBuffer` interrupt so partial output
survives; a job that never returns to Python is terminated after a grace period
and the next job starts a fresh interpreter. Globals are cleared between jobs;
only the workspace persists. `subprocess`, `os.system` and `multiprocessing`
raise "There is no shell in this sandbox". Packages are vendored, never
installed at run time: the vendored lock lists only the pinned wheels.

**The Deno host** (#0401) serves the container image and a checkout, which have
no Electron. It is Deno rather than headless Chromium because Chromium's sandbox
needs user namespaces, which Docker's default profile blocks. The backend spawns
`sandbox/host-deno.mjs` (`DenoHost`) with exactly this command:

```
deno run --no-prompt --no-config --no-lock --no-remote \
  --allow-read=<sandbox>/worker.mjs,<sandbox>/vendor/pyodide \
  --v8-flags=--max-old-space-size=<MIDINERO_SANDBOX_DENO_MAX_HEAP_MB> \
  <sandbox>/host-deno.mjs
```

— no `--allow-net`, `--allow-write`, `--allow-run`, `--allow-env`,
`--allow-ffi` or `--allow-sys`, with a minimal environment and `DENO_DIR` in
the temporary directory. Pyodide's `js` module therefore reaches only
operations Deno refuses (`sandbox/tests/harness_test.mjs` and the container
check prove `fetch`, WebSocket, sockets, host reads and writes, environment
reads and process spawning all fail). It speaks JSON lines on stdin/stdout,
each answer prefixed `midinero ` so stray console output cannot be mistaken for one.
One warm process serves the chat in use; another chat's job starts a fresh one,
and a process that misses its hard deadline (timeout plus 45 s) is killed and
replaced. The image carries the pinned Deno at `/usr/local/bin/deno` and the
harness at `/app/sandbox`. A checkout gets both from `sandbox/fetch.py`, which
the shared test command and `make dev` run. Windows x64 uses `deno.exe`. In the container only these permission flags keep sandboxed
code off the network; the backend's container itself has network access. There
is no separate `--network none` sandbox container (#0404); one is warranted only
if the container runs where a sandbox escape would be costly.

**The Electron host** (#0403) serves the desktop app and is preferred when its
channel exists. `desktop/src/sandbox.js` creates, on the first job, a window
that is never shown: `sandbox: true`, context isolation, no Node integration, no
preload, and a session partition (`midinero-sandbox`) the app window does not share.
It loads one fixed page from the privileged `midinero-sandbox://harness` scheme,
served only from the harness directory, with a `default-src 'none'` content
security policy (allowing itself, its worker, Pyodide's files and
`wasm-unsafe-eval`) and COOP/COEP so the interrupt buffer works. The partition's
`webRequest` handler cancels every request not on that scheme; permission,
navigation, redirect, `window.open` and webview handlers all deny; WebRTC is
limited to proxied UDP. The main process calls into the page with
`executeJavaScript`; the page never calls out. A renderer that crashes or
hangs is destroyed, its job gets a runtime error, and the next job builds a
fresh one. Closing the app window discards it, so it never keeps the app alive.
The shell offers the channel only when the harness is installed. On macOS and
Linux it is a socket pair the backend wraps with `socket.socket(fileno=3)`. On
Windows Node cannot make a socket pair, so the stdio entry is `'overlapped'`: the
backend duplicates the pipe handle out of its CRT descriptor, closes the
descriptor, and reads it through the Proactor loop's duplex pipe transport (the
one `create_pipe_connection` uses), refusing the host on any other loop. On every
platform the backend makes the channel non-inheritable at startup, so the
decoder, the Codex CLI and other processes it starts cannot see it, and nothing
listens on a pipe name or a port. `scripts/build_payload.py` copies the
harness and the verified Pyodide files into the payload, and
`scripts/check_payload.py` re-verifies every digest.

**Playbooks provide procedural memory in Admin chat with Data access.** Their
approved active revisions live with the books and are selected before planning.
Admin publication and verified use are reviewed through the app. Playbooks
guide the current task without granting authority. The legacy fact,
preference and goal rows keep their read API and FTS5 index. Neither legacy
memory tool is registered and those rows are outside automatic recall.
See [Agentic memories](ai-chat.md#agentic-memories).

### Durable turn ownership and tool audit

A chat turn is a first-class durable object, not just a request in flight. Every
accepted message claims the session's sole active `chat_turns` row
(`ChatTurnStatus` ∈ `active` / `completed` / `failed` / `cancelled` /
`superseded`); a concurrent send receives 409. Messages, tool audits, and
approval grants all carry that turn identity, so a superseded turn's pending
approvals can be invalidated together (`PendingApprovalBroker.cancel_turn()`)
rather than lingering as actionable cards. Startup recovery fails orphaned active
turns and cancels their pending audit rows before accepting traffic. The live
HTTP stream also registers a process-local `ChatTurnController` for model
request-read, model-idle, and whole-turn deadlines. Heartbeat frames keep the
client informed during silent provider waits. `POST
/api/chat/sessions/{session_id}/turns/{turn_id}/cancel` durably cancels an
owned active turn before cancelling the in-process provider task; the
controller and `PendingApprovalBroker` then invalidate pending work. The
approved-write path locks the same durable turn row immediately before
execution, so cancellation cannot allow a write to begin after its terminal
state is committed.

Underneath, a Pydantic-AI validation capability captures the model's raw
structured arguments **before** schema defaults or validation, preserving
omitted fields separately from explicit JSON nulls and retaining malformed
attempts. The durable `chat_tool_calls.args` JSON is immutable thereafter;
`terminal_status` and `error_code` are updated for validation, safety, approval,
execution, busy, timeout, failure, and success outcomes without copying commands
into activity, SSE, or model history.

Requests for a future multi-user scenario are out of scope today (see
[Single-user, no auth](#single-user-no-auth)).

## MS Money source-label mapping (#0390)

The importer uses the MS Money account handle and the `ACCT.fWatch` flag to
exclude watch accounts from the preview and commit, including their opening
balances, schedules, postings, and labels. Accounts with a missing or unset
flag remain eligible regardless of their names. See the
[MS Money account schema](https://github.com/kenlasko/monize/blob/main/docs/ms-money-data-model.md#acct-accounts).

`mnymoney.tables.MoneyBook` resolves `TRN.hcat`, `lHcls1` and `lHcls2` through
`CAT` into independent category/classification hierarchy paths.
`importmoney.MoneyPosting.source_labels` retains those paths under `category`,
`classification1` and `classification2`. `category_parts` separately retains the
native `CAT.hcatParent` name boundaries; labels are never derived by splitting a
flattened path on punctuation. This applies to posted register rows, not to
schedules.

By default (#0392), the native category/subcategory becomes exactly
`<parent>-<child>` with a literal hyphen and no added spaces. Spaces and
punctuation inside names survive. A leading native bookkeeping root named
`EXPENSE` or `INCOME` is excluded; a parent-only category uses its own name.
No child is invented. Missing categories remain unlabelled, even when payee
history or independent classifications could suggest a label. Money imports
bypass payee-consensus inference.

`POST /api/import-money/parse` returns sorted unique `label_sources` strings
in the form `dimension:full:path`, excluding ignored pseudo-accounts, plus
`label_defaults` (category source key to proposed name or null) and
`label_conflicts` (source keys requiring explicit resolution). The pure
`importmoney.native_label_plan` detects unexpected depth, empty names and
collisions between distinct native paths under case-insensitive, trimmed target
matching, including hyphens in names and paths under different bookkeeping
roots. Conflicts require an explicit mapping before commit; otherwise commit refuses
before financial writes and retains the preview for retry. A user can choose
distinct names, explicitly merge paths into one label, or skip a path with null
(or omission under the explicit-map contract). If distinct native paths have identical colon-delimited
source keys, the API refuses the import and asks for source category renaming;
the current mapping keys cannot distinguish them. Cycles and missing parents
also require source repair rather than silently truncating hierarchy.

**One Money import per database (#0460).** `money_import_record` is a singleton
with the uploaded file's name, UTC import time and committed summary. Commit
claims its row before preparing any financial rows, using SQLite's atomic
`INSERT … ON CONFLICT DO NOTHING`; a concurrent import cannot claim another.
The record and every imported row commit together or roll back together. A
successful import disables Money import for that database even if imported
accounts or transactions are later deleted. File › New… or restoring a backup
from before the import provides a database that can import again.

`GET /api/import-money/status` reports `imported`, nullable `filename` and
`imported_at`, and the saved `summary`. A database migrated with `mny:` FITIDs
gets a record with an unknown filename, no historical summary and the earliest
matching ledger row's creation timestamp. The shared `MoneyImportNotice`
component shows the record and available summary in Settings › Imports and
on `/import-money`; an imported database shows no upload controls. An unknown
status keeps upload controls unavailable until the status can be read.
`POST /parse` checks before parsing multipart input or reading file/password;
`POST /commit` claims the singleton before consulting its preview. Both refuse
an already-imported database with HTTP 409 and detail code
`money_already_imported`, plus an actionable message. The first import creates
schedules directly; there is no schedule refresh, prior-posting deduplication
or `override_conflicts` response field.

**Atomic Money import (#0459).** The commit service prepares accounts, payees,
schedules and their occurrences, labels and posted history in one session,
then commits once. Any preparation or commit failure rolls the transaction
back. Ordinary schedule creation still commits independently; the importer uses
the shared preparation path without that commit. A preview is consumed only
after success, so a refused or failed import remains retryable while the preview
is available. SQLite serializes competing singleton claims; only the winning
transaction imports data. Unsuccessful previews retain their own state.

`POST /api/import-money/commit` accepts optional `label_mapping`, keyed by those
exact source strings, with midinero label names or null as values. An explicit map
replaces the defaults, including `{}`: only mapped, non-null assignments compete.
Category wins, followed by classification 1 and then classification 2. Null or
omitted entries do not compete, allowing an explicitly mapped classification to
win. Unknown keys and blank target names are refused before financial writes.
Label names are trimmed, reused case-insensitively through the existing label
service, or created only when used by an incoming posting. Omitting the map or
passing null selects the native defaults. A later Money import is refused;
source mappings cannot be reapplied to relabel imported history.

The browser preview shows the suggested native names and editable source
mappings. Unedited previews use server defaults; editing sends an explicit map.
Blank fields skip a source. Each flagged source requires confirmation of its
chosen name or skip, with deliberate merging explained in the preview.

## Money rules

Money is **never a binary float**. The rule applies end to end:

- **Storage:** exact. A money column is `app.columns.Money`, which stores
  **minor units in an INTEGER column** in the app's single SQLite file; no
  money column is ever a floating-point type.
- **Handling:** Python `decimal.Decimal` everywhere in domain code.
- **Serialization:** money crosses the API as a **string**, through
  `app/money.py::money_str` — two decimal places, never scientific notation.
- **Derivations:** all calculation helpers live in `app/money.py` and are
  **tested to 100% line coverage** (see [`testing.md`](testing.md)).

A derivation that introduces `float` for money, or a column typed as a
floating-point type for money, is a review-blocking defect.

### The representation, and why it is integer minor units

SQLite has five storage classes and none is a decimal: a column declared
`NUMERIC` gets *numeric affinity* and lands in `REAL` — an IEEE-754 double —
whenever the value is not losslessly integral, which is exactly the type the
rule forbids. A double may well sum today's ledger to the cent; the rule is not
"money must come out right on the data we have", it is that the question is
removed rather than re-answered every time a scale changes, an amount grows, or
a derivation divides (#0302).

Exact digits as `TEXT` would be equally exact and unusable: the reporting
surface sums, window-sums, orders and compares money *in SQL*, and text compares
lexicographically — wrong for negatives and for varying widths, and a cast to
fix it reintroduces the float.

Three properties follow, and each is pinned by a test:

- **Scale is per column.** `Money` is scale 2. The non-money exact decimals —
  interest rates, `(10, 3)` liveness budgets in seconds — are
  `ExactDecimal(scale)` at their own scales and are never coerced to money's.
- **A value finer than the scale raises**, it does not round. A
  `Decimal("1.005")` reaching a money column is a bug upstream; rounding it into
  storage is how a total stops reconciling with its own rows. A `float` bound to
  such a column is refused at the boundary for the same reason.
- **The read-back carries exactly the column's scale**, so `money_str` is stable:
  `100000` comes back as `Decimal("100000.00")`, never as `Decimal("1.0E+5")`,
  which would put `"1.0E+5"` in the JSON.

The conversion is a pure function pair in `app/money.py`
(`to_minor_units`/`from_minor_units`), computed on the `Decimal` digit tuple so
the answer does not depend on the caller's decimal context; `app/columns.py` is
the thin SQLAlchemy binding. `tests/test_money_columns.py` reads the declared
type back out of a real database for **every** `Money` column in the schema, so
a money column added later fails the gate rather than being remembered.

**One deliberate exception to "the helpers live in `app/money.py`".** The
curated reporting views re-implement a slice of that arithmetic in SQL so the
agent's read-only queries can compute exactly — the bill sign convention
(`CASE WHEN kind = 'bill' THEN -amount ELSE amount END`), the HELOC derivations
twinned with `app/heloc.py`, and the effective-amount rule of
`app/recurring.py`. Those are *twins*, not forks, and must be changed in
lockstep; an integration test reconciles each against its Python counterpart
over the same data.

The **forecast is not a twin**: `agent_reporting_forecast` is materialized from
`build_forecast` itself (see
[The curated reporting surface](#the-curated-reporting-surface)). Arithmetic in
the views is exact because money is integer minor units, so `sum`, subtraction
and comparison need no decimal type at all.

**One date basis, named in two places on purpose.** Every "what day is it"
question — a bill's overdue days, the forecast's first day, a HELOC snapshot's
age — is answered from the stored `local_timezone` setting, through
`app/clock.py::today()` in Python and `local_today()` in SQL — the latter
registered on every connection from the former. No module under `app/` calls
`date.today()` (a test enforces it) and no curated view uses `date('now')`,
because both read a zone nobody chose — the server's locale and UTC
respectively. If the two halves disagreed, then for the hours between local
midnight and UTC's the agent would call a bill a day more overdue than the UI
shows (#0190).

The zone is a **stored setting** changed from the Settings page (see
[Configuration](#configuration-what-moves-and-what-does-not)), so both halves
read the same column: Python reads the per-request snapshot, and
`local_today()` calls `app/clock.py::today` itself rather than baking a zone
in, so **no settings save runs DDL**. The propagation rules are in
[`database.md`](database.md#the-reporting-surfaces-date-basis).

**One signed balance, shared by every debt account.** A credit card and a HELOC
use the *same* convention as each other and as every bank account: `balance =
opening_balance + sum(entries)`, where **debt is negative**, a charge or draw is
negative, a payment is positive, and an overpayment is a positive account
credit. There is no per-kind sign conversion anywhere — the accounts list, the
sidebar, ledger running balances, net-worth totals and the `agent_reporting`
views all show that one value. A **positive** "amount owed" exists only as a
named derivation (`app/heloc.py::amount_owed`, `max(0, -balance)`) and may
appear only under a label that says "Amount owed". It never substitutes for the
signed balance in shared account data.

**Masking is a privacy contract, not formatting.** The frontend's "hide amounts"
toggle routes every displayed money string through
`frontend/src/utils/money.ts::maskFormatted`, which redacts to a **fixed
magnitude** — `-$250.13` and `-$12,004.71` both render as `-$X,XXX.XX`. A
digit-for-digit redaction would preserve the number of digits and so leak the
order of magnitude of every balance on screen, which defeats the point of the
toggle. Any new money-rendering path must mask through this helper rather
than reimplementing the replacement.

The mask is **in-memory UI state** (#0424), held by the privacy store
(`frontend/src/stores/privacy.ts`) and switched only by the sidebar toggle.
Each launch and each window reload starts unmasked; navigating within the app
keeps it. Nothing stores it: no database column, no settings entry, no
`localStorage`, no environment variable, and toggling makes no API request.
A mask hides amounts from whoever is looking at the screen now, so it belongs
to neither a database file nor the machine. Report frames get the current mask through the report bridge
(`report-runtime/bridge.ts`), and masking never removes source data.

**Every displayed amount is two decimals.** `money.ts::formatUsd` defines the
USD display convention — exactly two fraction digits, non-finite degraded to
`$0.00`. `formatCents` renders exact integer-cent balances with that same
convention and privacy mask, without converting the total to a float (#0386).
`formatMoney` is `formatUsd` plus the privacy mask read from the store;
a renderer that resolves masking itself (a chart told whether it is masked,
rather than reading the store) calls `formatUsd` and applies `maskFormatted`.
Nothing renders a raw JavaScript number: a value summed in the frontend for
display — the forecast chart's per-day account total — carries binary float
error that would otherwise reach the screen.

## MVP data model

`backend/app/models.py` declares **35 tables**, created by the baseline and the
revisions that extend it (see [`database.md`](database.md) §
*The migration path*). The import/ledger core is the shape everything else
hangs off:

* `accounts` — a bank/credit-card/HELOC account the user manages (`kind` is
  `checking` | `savings` | `credit` | `heloc`). A `heloc` also carries the
  facility's current **terms** — `credit_limit` and `interest_rate`, nullable
  and non-negative — which are account state, not dated facts. See
  [The HELOC account](#the-heloc-account).
* `heloc_snapshots` — dated **lender-reported** HELOC figures the OFX export
  cannot reconstruct: `amount_due`, `next_due_date`, `payoff_amount`,
  `payoff_through_date`, `interest_ytd`, `interest_prior_year`, `late_fees`,
  each independently nullable and non-negative, stamped with `as_of`. Saving
  appends a row; nothing here duplicates the ledger balance or a derivation.
* `account_identifiers` — a source account's natural key, the binding target for
  QFX imports. Bank importers key on `(kind, routing_number, account_number)`;
  credit importers on the account number. This is what lets a repeated import of
  the same statement route to the same account. A HELOC ships in the *bank*
  container, so it keys like a bank source.
* `import_batches` — one row per committed QFX statement import and per
  non-empty Money import run, recording its source and completion time. A
  Money run spanning several accounts has one shared batch; a Money run with no
  fresh postings creates no batch. Reporting deliberately chooses the newest
  batch whose linked imports inserted at least one entry, so a fully deduplicated
  QFX re-import cannot displace the latest actionable scope.
* `imports` — one row per imported account statement, recording
  inserted/skipped counts. `batch_id` links it to the run that produced it.
* `ledger_entries` — the running ledger; each row is a dated, signed amount
  (`date`, `amount`, `payee`, `memo`, `check_num`, `source`, `fitid`). Ordered
  by `(account_id, date, id)` for keyset pagination; a partial-unique index on
  `(account_id, fitid)` gives import dedup. Imported rows carry `import_id`, so
  their exact batch is recoverable without guessing from transaction dates.
* `ledger_import_overrides` — the full-original-row sidecar (AC.7): when an
  imported entry is edited, the pre-edit imported values are snapshotted here so
  the UI can show what changed.

The rest group into families:

* **Ledger enrichment** — `transfers`, `payees`, `labels`,
  `ledger_entry_links`.
* **Recurring & forecast** — `recurring_items`, `recurring_occurrences`,
  `recurring_occurrence_overrides`,
  `ledger_occurrence_links`. See
  [Occurrence amounts](#occurrence-amounts-one-writable-location-per-fact).
* **AI chat** — `chat_sessions`, `chat_turns`, `chat_messages`,
  `chat_uploads`, `chat_tool_calls`, `chat_reports`, `chat_report_revisions`,
  and `memories` (full-text indexed by `memories_fts`, #0327). Playbook
  revisions, drafts and the active-only `playbooks_fts` index are per database.
  The database also holds tool policy rules and their structured audit events.
  See [`ai-chat.md`](ai-chat.md) and
  [Report document storage](#report-document-storage).
* **Operational** — `application_settings`, the single-row per-file settings
  singleton (`local_timezone`, `query_financial_data_enabled`), and
  `grid_layouts`; every other setting is in the app-wide settings file (#0425).
  See
  [Configuration: what moves and what does not](#configuration-what-moves-and-what-does-not).

### Single-label classification (#0374–#0377)

Ledger entries and recurring series each carry one nullable `label_id` pointing
to the shared `labels` catalog. There is no independent Budget allocation and
no classification association table. Labels retain ids, names, outline colors
and the `spending_visible` preference. Ledger, series and imports use the same
classification. Budget groups by this
reference, with an explicit unlabelled remainder; transfers remain excluded
from financial spending and income totals.

Migration `0017_single_labels` collapses an older file's Budget categories and
tags to one label per record: an explicit Budget category wins, then the lowest
attached tag id, else the record is unlabelled. Catalog rows, financial rows,
import identity, calendar anchors, overrides and occurrence history are kept.
The collapse is irreversible — a rollback needs a pre-upgrade backup, which the
desktop app takes before it upgrades a file (#0458) — and its
DDL and data changes share a savepoint, so a failed conversion restores the old
schema. Revisions before it use frozen pre-label reporting DDL in
`app/reporting_legacy.py`; the reporting contract is `app/reporting.py`.

Create/update contracts accept `label_id`; PATCH null clears it and omission
preserves it. The ledger editor and recurring form offer one Label selector.
Catalog find-or-create is case-insensitive. Label deletion is refused while a
ledger entry or recurring series uses it.

Manual Enter inherits the series label unless explicitly replaced or cleared.
Reconciliation preserves an existing bank label and otherwise inherits the
manual row or series label. A label-only imported edit does not change bank
originals or imported status. Transfer legs may carry independent labels; labels never
change their signed amounts or the Budget transfer exclusion. Search supports exact label names, unlabelled
selection, and a label-id scope for Budget drill-down. Bulk replacement/clearing
resolves all selected matches before writing, including unloaded pages.

Payee-consensus inference in `app/autolabel.py` chooses the unique most-supported
label with at least two distinct similar historical entries. A top-support tie
produces no assignment; duplicate evidence cannot increase support. Re-imports
preserve explicit assignments. Money uploads use
[the source-mapping contract](#ms-money-source-label-mapping-0390) instead.

### Budget derivation and API (#0366, #0378)

`app/budget.py` is pure. `budget_service.build_budget` gathers active schedules,
pending dates, remaining counts, anchors, overrides, ledger entries and labels
through repositories. Both `GET /api/budget` and `read_budget` use this service.
Both roles can read it with data tools enabled, independently of compute and SQL.
Neither path mutates schedules. Optional inclusive `start` and `end` bounds
resolve to the oldest ledger date and today respectively; an empty ledger uses
today, and an omitted start never exceeds the resolved end.

The reference window is **today through the day before the clamped twelve-month
anniversary**, inclusive (365 or 366 days). Pure `project_transactions` enumerates
schedules using the same anchors, finite counts and overrides as Cash Flow.
Overdue dates do not enter the rate. Finite recurring schedules contribute only
their actual reference occurrences. One-time schedules contribute no recurring
rate: the separate dated `one_time` list reports their projected reference-window
amounts, including occurrence overrides, for spending and deposits. Finished or
out-of-window one-time items do not appear in that list. The exception list
retains overdue, one-time and finite details. Inactive schedules, synthetic card
payoffs and future register entries are not recurring plan inputs.

Planned amounts multiply recurring reference amounts by the inclusive selected
span divided by the inclusive reference span. A past span therefore compares
actuals with **today's plan**, not a historical snapshot. Household plans round
once to cents; largest-remainder label allocation reconciles exactly, with ties
ordered by label id and Unlabelled first. Actuals include dated ledger entries
in the requested span, including future entries explicitly requested. Each
contributes once through `label_id`; transfers, linked transfer legs and zero
amounts are excluded. Negative amounts are gross outflows and positive amounts
are gross inflows. **Positive refunds count as inflows** because no purchase
link exists. Visibility preferences do not change these financial totals.

The response uses exact two-decimal strings for reference, planned and actual
amounts and `variance = actual - planned`. Each direction includes an explicit
Unlabelled row, even at zero, plus labels with actual activity or a current plan.
Optional `label` filtering happens after household cent allocation, preserving
the row's planned amount; totals, exceptions and dated one-time items follow
that scope. Resolved dates, reference dates, basis and refund/variance policies
make the comparison inspectable.

### Budget page and exact drill-down (#0367, #0378)

`/budget` uses `BudgetView.vue` and the shared API. Its default is the inclusive
last 90 days, with past 30/90 days, year to date, last twelve months and custom
periods. Custom bounds must be ordered and end today or earlier. Forecast-style
period buttons and custom date inputs share one horizontally scrollable line;
the label chooser and legend occupy the next row. The compact layout (#0388)
shows one spending chart with paired, touching 14px planned/actual bars,
12px amount labels and 6px gaps between pairs, a short recurring-rate note and a
conditional list of one-time bills.
Amounts, including chart labels/tooltips and dated one-time bills, follow the
privacy mask. The API's totals, inflows and exceptions are not drawn as
secondary charts, tables or scope controls on this page.

Admins choose visible spending labels through a modal and the persisted spending
visibility preference; read-only users cannot edit it. Unlabelled is always
visible. Cancelling discards draft choices; failed saves retain the prior chart
selection. Income-only label preferences are preserved. Narrow windows keep
the same chart and compact controls.

A chart selection opens Ledger Search with the response's exact bounds,
`labelScope` (label id or `unlabelled`) and `budgetDirection` set to `outflow`.
The repository applies transfer eligibility, sign and label filters before
counts, sums and pagination. Bulk label replacement/clearing retains the exact
scope, including unloaded pages. Search visibly identifies and can clear the
Budget scope. Post-write revision reloads Budget after chat changes its inputs.

### Budget Only lifecycle (#0380)

A recurring bill may carry `budget_only=true`; deposits cannot, enforced by
service validation and a SQLite check constraint. The flag defaults to false.
These allowances appear in future Cash Flow and the recurring Budget plan,
while actual spending comes only from labelled ledger entries. Enter, manual
matching and reconciliation acceptance refuse them; automatic matching excludes
them.

An active allowance due strictly before local today resolves as `dismissed`.
Resolution records its effective overridden amount, removes that override,
consumes one finite remaining count and advances using the calendar anchor.
It creates no ledger entry or reconciliation link. Existing later pending rows
are reused; one-time and exhausted schedules have no successor. Inactive
schedules do not catch up, and today's date remains current. Turning the flag
on catches old dates; turning it off first preserves elapsed dismissal history
and leaves the next date under ordinary bill behavior.

`recurring.pending_after_elapsed` derives the surviving pointer and count without
I/O. Budget, Cash Flow, Bills composition, upcoming occurrence dates and curated
reporting apply that same derivation before persistence, so read-safe requests
never write to achieve catch-up. `services.dismiss_elapsed` records history at
writable seams: creation/update/Skip, startup after timezone initialization and
a background task checking every sixty seconds. Its caller owns the transaction;
repeated catch-up is idempotent. Reporting uses registered pure scalar functions
for effective date/count and identifies stored elapsed pending rows as dismissed.

The recurring form has a bill-only Budget Only checkbox (#0381), with a
dismissal warning when enabling it on an overdue ordinary bill. Bills has a
sortable Type column (Bill, Deposit, Budget Only), hides Enter for allowances
and excludes them from reconciliation choices. The usual role checks protect
writes; read-only users can sort and inspect. The create/update chat tools
carry the flag through the same prevalidation, approval and audit paths, and
reject Budget Only deposits before approval. Denied proposals leave schedules
and dismissal history unchanged. Contextual help and the user guide
distinguish allowances from ordinary Skip.

### Occurrence amounts: one writable location per fact

A series (`recurring_items`) has one `amount`, and only its current occurrence
is a row: the next one is materialized when the pending one is entered or
skipped or dismissed. A user can give any of the next occurrences its own amount
(#0317), and the rule every reader follows is the **effective amount** — the occurrence's override when one exists, else the series amount
(`app/recurring.py::effective_amount`).

* **`recurring_occurrence_overrides`** holds an override, keyed
  `(item_id, due_date)`, a positive `Money` column, cascading with its series. A
  row exists only for a date the series still projects. A $0 override is
  refused: an occurrence the user will not pay is skipped or hidden.
* **The pending occurrence carries no amount.** `recurring_occurrences.
  scheduled_amount` is null while pending — a `CHECK` enforces
  `(status = 'pending') = (scheduled_amount IS NULL)` — and is written once, when
  the occurrence is entered, accepted or skipped, with the effective amount it
  was due at. The override row is deleted in the same step, so the amount moves
  rather than being copied: the store is the only place a future amount lives,
  and a recorded amount is history, never rewritten.
* **Dates are the forecast's dates.** `app/recurring.py::occurrence_dates` steps
  from the pending date one period at a time using the series' `anchor_day`,
  stopping after a finite series'
  `remaining_count` (which counts the pending occurrence, #0324) — the chain
  `app/forecast.py::project_transactions` projects — so an override made months
  ahead is the amount that occurrence carries when it becomes pending.
* **Calendar anchor (#0362).** Calendar month, quarter and year steps clamp
  to a short month without losing the intended day: January 31, February 28,
  March 31. Day-count cadences do not clamp. Creation, an explicit next-date
  change and the initial Money import take the supplied date's day as the new anchor.
  The grid API exposes the anchor for the form's finite-series end-date hint.
  A nullable anchor supports raw imported/seeded rows: projection uses the seed
  day, and the first advancement persists it. Frequency-only edits preserve it.
* **Finite skips (#0363).** Each skipped pending occurrence consumes one
  remaining count, just as entering it does. At zero no successor is created
  and no future overrides remain. A skip with no eligible pending occurrences
  changes neither the count nor the pointer. If a later pending row remains,
  it becomes the series pointer.
* **Series edits.** Amount, payee, account, label and memo keep every override. A
  next-date, frequency or remaining-count change discards the overrides that no
  longer land on the schedule (`surviving_override_dates`); deactivating or
  deleting a series removes them all.
* **Money imports (#0460).** A completed Money import cannot be repeated, so
  a later Money file cannot refresh a series or discard its overrides.
* **API (#0319).** `GET /api/recurring/{id}/occurrences` lists the next 24
  occurrences (fewer for a finite series, none for an inactive one) with
  effective amounts and an `overridden` flag; `PUT` on the same path writes a
  batch of overrides all-or-nothing — each date one of those 24 and listed once,
  each amount positive with at most two places, and an amount equal to the
  series (or `null`) clearing the override; `GET
  /api/recurring/{id}/override-impact` previews which overrides a proposed next
  date / frequency / remaining count would discard. The two reads are
  `@read_safe`; the `PUT` is behind the write gate like every other recurring
  write.
* **UI (#0320).** The Bills grid's Edit opens a chooser (`EditChoiceDialog`):
  *Edit series* (`RecurringFormDialog`, which asks `override-impact` and warns
  how many overrides a schedule change would discard before saving) or *Edit
  individual occurrences* (`OccurrencesDialog`: a read-only series summary and
  the next 24 dates, each amount editable, an override marked and resettable,
  saved in one request). Amounts are compared in whole cents
  (`utils/money.ts::centsOf`), never as floats.
* **Readers.** The forecast (`forecast_service` loads the overrides into each
  `forecast.Series`), the matcher (`list_match_candidates`), the reconciliation
  payload (ledger super row and `ReconciliationDialog`), the Enter-in-ledger
  prefill and the Bills grid row all read the effective amount; a recorded
  occurrence reads what it recorded (`occurrence_amount`). The grid row carries
  `amount_overridden`, and the grid shows an overridden next payment at its own
  amount, marked, with the series amount in its tooltip (#0321). The curated
  `agent_reporting_recurring_items` and `agent_reporting_recurring_occurrences`
  views apply the same rule in SQL.

### Reconciliation links: accept, unmatch and delete (#0428)

A `ledger_occurrence_links` row is `proposed`, then `accepted` or `rejected`.
Accept enters the occurrence, points it at the bank row and advances the series.

**One proposal per occurrence (#0440).** The partial unique index
`uq_link_occurrence_proposed` allows at most one `proposed` link per
occurrence, so a path that misses the rule fails loudly. The import matcher
(`services.propose_links_for_entries`) hands targets out with the pure
`matching.assign`: every confident (entry, occurrence) and (entry, manual entry)
pair is ranked by score and taken greedily. The highest score wins a contested
target whatever order the import lists entries in. A loser falls back to its
next-best confident target, or gets none. Ties go to the bill, then the lower
entry id. An entry that already holds an `auto` proposal on one of the
account's pending occurrences competes too. If it loses, the link becomes
`superseded` and it gets its own next-best. A new entry that loses an occurrence
is recorded on it as a `superseded` link. A `manual` proposal (**Match to
bill**) is never displaced by an import, and it displaces whatever was proposed
before it. An (entry, occurrence) pair the user rejected is never proposed
again. Since only one row can hold the proposal, Accept never strands another.

**Unmatch** (`POST /api/accounts/{id}/ledger/{entry_id}/reconcile/unmatch`,
`services.unmatch_occurrence_link`) is the exact inverse, and only the series'
latest recorded occurrence can be unmatched:

- The occurrence is `pending` again with a null pointer. A recorded amount that
  differs from the series amount becomes its override again.
- The successor that Accept materialized is deleted along with its links. Its
  proposed rows go back through the import matcher.
- `next_date` steps back, and a finite `remaining_count` gets its count back.
- The link becomes `rejected`, so the row stays unmatched until it is matched
  again.
- Rows that lost the occurrence (its `superseded` links) and now have no link
  compete for it again. The latest hand-picked one is restored as it was.
  Otherwise the import matcher gives it to the best of them, and the rest fall
  back to their next-best.

An older occurrence is refused with the date of the later recorded payment. The
ledger row, including its label, is never modified.

**Invariant:** no `entered` occurrence is left without its ledger entry.
`services.delete_ledger_entry` releases the occurrence before deleting the row,
for the API and the agent tool alike. The latest occurrence is reopened, as
Unmatch would. An older one becomes `skipped` and keeps its recorded amount.
The `ON DELETE SET NULL` pointer is only a backstop.

### The curated reporting surface

There is a **model-facing** set of relations, distinct from the
application-facing tables, defined in `app/reporting.py`; a migration that
changes the surface recreates the views from it, while earlier revisions use
frozen DDL. Its stored relations are `agent_reporting_` + `accounts`,
`heloc_snapshots`, `ledger_entries`, `labels`, `payees`, `recurring_items`,
`recurring_occurrences`, `recurring_amount_overrides`, `import_batches`,
`latest_import_entries` and `latest_import_label_evidence`.
`agent_reporting_forecast` is materialized per query from the shared service
rather than stored.

SQLite has no roles, grants or schemas, so the surface is guarded by the three
layered mechanisms above and named by a prefix rather than a schema (#0304).
Attaching the file under an alias would name the whole database, and every
curated name would collide with the table it derives from. Account and routing identifiers, chat and audit rows, memories and
operational tables are unreachable, and `tests/test_reporting.py` enumerates
every table in the schema to prove it.

`agent_reporting_accounts` carries the HELOC surface (story #0180):
`credit_limit_cents`, `interest_rate_micros`, and the derived
`amount_owed_cents`, `available_credit_cents` and `utilization_millipercent`
(all three `NULL` on non-HELOC kinds, so a card's balance can never be read as a
facility's availability). `agent_reporting_heloc_snapshots` exposes each dated
lender report with an `is_latest` flag. Those derived columns are a **twin of
`app/heloc.py`**, subject to the lockstep rule — an integration test
reconciles the two over the same data so they cannot drift.

Recurring transfers (#0387) use one outgoing bill schedule with nullable
`to_account_id` naming a distinct bank destination. Bills has a **New transfer**
button opening a transfer form with From account, To account, amount and
schedule. Transfers have no payee relationship or payee field, including during
entry and editing; their display description is Transfer. Existing bills can use
**Convert to transfer** in the Edit chooser. The grid displays Transfer and both
account names. Budget Only and transfer destinations are
mutually exclusive. Imported bills are ordinary bills until configured as
transfers; payee text never selects a destination.

The pure forecast expands each pending transfer occurrence into a negative
source leg and positive destination leg at the same effective date and amount,
including overrides, finite counts, calendar anchors and overdue catch-up.
Both legs share `(item_id, due_date)` for Skip/Hide; render keys additionally
include account id. Filtering either account retains its leg; selecting both
conserves the combined balance. Budget excludes transfer schedules and linked
ledger transfer legs. Enter atomically creates the two ledger rows and their
transfer link, records the source occurrence once and advances once. Future
entered transfers project only their ledger legs, without scheduled duplicates.
Automatic single-row recurring matching excludes transfers. Manual recurring
reconciliation requires a complete linked source transfer with the correct
destination, opposite amounts and the same date; manual-entry reconciliation
substitutes each bank-imported leg into the existing transfer.

The forecast grid's **Balance** column follows Amount (#0386). Its pure
`frontend/src/utils/forecastRows.ts` derivation starts with the selected
accounts' current balances, then adds each visible row in projection-date,
original-due-date, item-id order. Signed amount strings become integer cents
through the money helpers; accumulation and formatting use exact integers.
Hidden rows show no balance and contribute nothing. Selection and Hide/Show
recompute locally; selected credit-card lines use their returned forecast
anchor and payoffs. The last visible row of each day agrees with the chart's
selected-account aggregate. Negative balances use the negative color, and
amount masking also masks balances. Clicking a grid row pins a label-free vertical
marker at its projection date in the chart. Clicking the chart moves the same
marker and scrolls/highlights the corresponding grid row. The marker is a silent
ECharts mark line, independent of the hover pointer and tooltip; dates
outside the displayed chart range have no marker. Skip and Hide/Show actions do
not change the pinned date.

Overdue pending bills and deposits project on the application's local today
(#0385), one row per occurrence, oldest first before today's on-time rows.
`due_date` retains the original occurrence identity for display and actions;
`projection_date` controls span inclusion, daily balance effects, chart/grid
navigation and hiding. Days before today stay at the balance-as-of-today
anchor. A span excluding today excludes overdue projections. Budget Only
schedules still dismiss elapsed occurrences and never become overdue.
The API, `read_forecast` export and materialized `agent_reporting_forecast`
relation share this derivation. Filter the relation by `projection_date` for a
forecast window; daily-balance rows carry that day's date in both date columns.

**The forecast has one implementation.** `agent_reporting_forecast` is
materialized per query from `app/forecast_service.py::build_forecast`, the same
function `read_forecast` calls, so there is no SQL copy of `app/forecast.py`'s
recurring, future-register, credit-card-payoff and daily-balance projection to
keep in lockstep (#0304).

## Configuration: what moves and what does not

The app's configuration is split in two along one line (#0197): **can a
running process be trusted to rewrite this about itself?** `app/config.py` keeps
everything where the answer is no. `app/runtime_settings.py` serves everything
where it is yes — changed from the Settings page, in effect on the next request
with no restart.

The runtime half is split again, because the desktop app can open more than
one database file and a database is something people pass around. **A setting
stays with the file if it changes what the books mean or what may be done with
them. A setting about the machine, the AI provider or the person using the app
is app-wide** (#0425):

| Home | Settings | Why |
|---|---|---|
| `app/config.py` (environment) | connections, the authorization boundary, safety bounds — below | a running process must not rewrite them |
| the database's `application_settings` row (**per file**) | `local_timezone`, `query_financial_data_enabled` | the date basis of these books; whether the agent may query these books |
| the settings file (**app-wide**) | every other runtime setting, `help_dismissals`, `active_model_source`, `custom_model_sources`, `chat_mcp_services`, `chat_policy_installation`, `sandbox_backend`, `env_settings_adopted_at` | the machine, the provider and the person; opening a file must not point chat at another endpoint, change the port, or turn off the localhost token |
| the database's `mcp_access` table (**per file**) | container MCP token verifier (#0481) | access belongs to the database served by the container |
| the database's `grid_layouts` table (**per file**) | each data grid's column order, hidden columns and widths (#0437) | the one person-level exception: layouts travel with the books — below |

**Grid layouts are per file (#0437).** How a grid's columns are arranged is
about the person reading the books, which by the rule above would make it
app-wide. Layouts live in the database instead, in a `grid_layouts` table of
their own: each file keeps its
own layouts, switching files switches them, and a file passed to someone else
carries them. The exception is safe because a layout is presentation only. It
changes what is drawn, never a filter, a total, a running balance, a selection
or masking, and it cannot point the app anywhere, so the threat that keeps the
provider, port and token out of a file does not apply. The table is not in the
agent's reporting views and the SQL authorizer refuses it like every other
base table, because it says nothing about the money and the agent has
no reason to read it. Writes go through `app/repositories.py`, which validates
every layout with `app/grid_layouts.py`: an allowlisted grid id, short column
ids, widths clamped to 24–2000px, and a stored document of at most 8 KiB. The
backend does not know any grid's columns; the frontend drops an id it no
longer has and puts a column the layout omits in its default place. `GET
/api/settings/grid-layouts` reads every layout, `PUT …/{grid_id}` replaces one
and `DELETE …/{grid_id}` resets one, and both roles may use them.

The settings file (`app/settings_file.py`) is JSON at `MIDINERO_SETTINGS_FILE`,
by default `<app dir>/settings.json`: the repo root in a checkout (git-ignored),
the per-user application directory in a desktop launch, `/data` in the
container. The variable is separate from `MIDINERO_APP_DIR` so a test
gets its own file while the Codex home and provider tokens stay
where they are. The first entry point to run creates it with every value at
its default, owner-only: `app.migrate`, `app.serve --desktop-port`, or the
lifespan — after the schema check, so a server started on an unmigrated
database cannot write defaults before `app.migrate` has copied into it. Every
write is validated (`runtime_settings.coerce` for registry settings) and
replaces the file atomically; reads are cached on the file's identity and
modification time, so `make dev` and an unpackaged desktop launch sharing the
repo-root file see each other's writes. A file that is not valid JSON, or holds
an invalid value, stops startup with a message naming the file and the field;
it is never reset to defaults. Unknown keys are ignored with a warning.

**Moving existing values, once.** In `app.migrate`, before Alembic runs, a
missing settings file is created; when `MIDINERO_SETTINGS_COPY` is on (the
default) and the database being migrated still has the app-wide columns,
their values are validated and copied into it first, defaults filling gaps. A
failed copy stops `app.migrate` before the migration, so the database is
unchanged. Migration `0028` then drops those columns; on any database migrated
once the file exists they are dropped unread. The copy reads only the launch
database — the desktop shell turns it off for every file opened from its menu
— because a file someone else made must not be able to point chat, with
financial data and uploads, at their endpoint, or open the localhost API.

**Each API field reads and writes its own home:** `/application` and the help
endpoints through the registry, `/agent-tools` across both (`query_financial_data_enabled` on the row, `sandbox_backend` in
the file; a write of both validates both, writes the row uncommitted, then the
file, and rolls the row back if the file write fails), `/providers` in the
file. Each descriptor carries `scope` (`file` or `app`) and the Settings page
marks the two per-file settings as applying only to the open file.

### The runtime settings

The runtime settings have built-in defaults. Custom endpoint metadata and the
active source are in the settings file, outside the generic setting
descriptors; their Admin-only management API keeps their model routes separate
from Codex's. The one model route, `chat_model`, is
empty by default — an override, not a copy of the default — and the provider
base URL is not a setting, because the profile supplies it (#0326). The route
has its own reasoning effort (`chat_reasoning_effort`; an empty
model or effort sends the route's built-in default on the `openai` provider and
the Codex profile's elsewhere, `app/llm.py::route_for`), and the model and
effort fields are selects filled from what the provider serves
(`GET /api/settings/models`):

| Group | Settings |
|---|---|
| General | `local_timezone`, `desktop_port`, `desktop_token_required` |
| AI Models and API | `codex_home_owned`, `chat_model`, `chat_reasoning_effort` |
| AI Capabilities | `web_search_max_uses`, `web_search_live` |
| AI Advanced | `chat_model_read_timeout_seconds`, `chat_model_idle_timeout_seconds`, `chat_turn_timeout_seconds`, `chat_sse_heartbeat_seconds`, `chat_model_retries` |

Workflow-help preferences are a separate operational subregistry in the
settings file (#0349; app-wide because the screens are learned once, not once
per file): `help_dismissals` stores independent `bills`, `forecast` and `skip`
flags. `GET /api/settings/help` reads them; `POST
/api/settings/help/{topic}/dismiss` sets one allowlisted topic. Both roles may
use these read-safe operational endpoints. They do not expose generic settings
writes or mutate financial records, and no browser-local or environment value
competes with this stored preference.

`WorkflowHelp.vue` provides focus/hover tooltips and native modal help in Bills,
Forecast and Skip. A topic opens automatically until permanently dismissed;
Close and Escape close it for now, while its question-mark button always reopens
it on demand. Native dialog focus containment and explicit focus return keep the
controls keyboard accessible. Failed preference reads leave automatic help
closed and on-demand help available; failed dismissals stay open with an error.
The content follows the bank-account/full-card-payoff workflow in the
[user guide](bill-workflow.md), emphasizing actual spending labels over forced
allowance matching, and explains that Budget Only allowances dismiss
automatically.

The Settings UI presents the active model setup as three exclusive choices:
User Codex Profile (external home), Custom Codex Profile (midinero-owned home), and
Custom API (a named endpoint). The first two share Codex route settings; the
Custom API panel manages its own chat model, effort and token. AI Capabilities
contains search and the SQL-query toggle.

**One source of truth.** A runtime setting has no field in `app/config.py` and
no line in `.env.example`: two values for one setting can disagree with no way
to tell which is stale.

The prices and the durations are exact decimals at their own scales, and go out
on the wire as **strings**
for the same reason every money field does: JSON has one number type and it is a
binary float, which is exactly how an exact `0.27` becomes a cost report nobody
can reconcile.

### What stays in the environment

Three groups stay in the environment, and stay unreadable through the API:

- **Connections and credentials** — `MIDINERO_DATABASE_URL`. A database
  setting cannot live in the database. When Codex is active, its base URL,
  model, reasoning effort and credential come from the selected
  **Codex profile** (`$CODEX_HOME` or `~/.codex` by default;
  `<application directory>/codex` with `codex_home_owned` on), read by
  `app/codex_profile.py` on every model call and configured with Codex itself.
  A value the profile supplies is not also a setting; the stored routes
  override only its model and reasoning effort, per route. Web search is
  that provider's hosted tool, so no search key exists. The credential
  is never in the stored settings or served through their read API. When midinero owns
  the selected Codex home, the Codex CLI writes `auth.json` beneath the
  application directory during device sign-in (#0355); that directory must be
  private and persistent. `MIDINERO_CODEX_CLI` names the CLI executable for a
  source checkout, while packaged runtimes supply their pinned binary.
  For a midinero-managed custom endpoint (#0358), the settings file instead stores
  `active_model_source` and `custom_model_sources` metadata, including each
  endpoint's own route choices. Its bearer token is an atomic owner-only file
  under `<application directory>/provider_tokens`, separate from SQLite and
  both Codex homes. `app/model_sources.py` is the active-source resolver, and
  `app/llm.py::build_model` is the single model-client seam. No secret is
  returned by settings or diagnostics.
- **The authorization boundary** — `MIDINERO_IDENTITY_ROLES`,
  `MIDINERO_IDENTITY_DEFAULT_ROLE`, `MIDINERO_IDENTITY_ANONYMOUS_ROLE`. An
  unproxied request already resolves to `Admin`; if it could also rewrite the
  role map, the boundary would be decorative.
- **Safety bounds and modes** — the `MIDINERO_PYVISOR_*` limits the model is
  documented as unable to raise and `MIDINERO_TEST_MODE`.

### What a deployment sets

The split above says *where* a setting lives. This says what an operator has to
supply to run the image (#0215). The image contains no
`.env`, and **process environment is the deployment path**: a missing `.env` is
normal rather than an error, and if one is mounted anyway, process environment
wins over it — pydantic-settings ranks environment variables above the env file,
so a mounted file is a set of defaults, never an override.

| Variable | | Absence means |
|---|---|---|
| `MIDINERO_DATABASE_URL` | optional | the file `app/appdir.py` chooses (#0311) |
| `MIDINERO_SETTINGS_FILE` | optional | `<app dir>/settings.json` (#0425) |
| `MIDINERO_SETTINGS_COPY` | optional | on: `app.migrate` may copy the launch database's old app-wide values into a missing settings file |
| `MIDINERO_BACKUP_DIR` | set by the desktop shell | automatic backups are unavailable (#0457); the container and `make dev` have none |
| `MIDINERO_UPGRADE_BACKUP` | optional | on: `app.migrate` backs up a file behind head before upgrading it, when a backup folder is set (#0458) |
| `MIDINERO_DISPOSABLE_ONLY` | set by the test runners | `app.backup` copies any file; under it, only `*.test.db` (#0452) |
| `MIDINERO_APP_DIR` | optional | the same module chooses, from the marker below |
| `MIDINERO_STATIC_DIR` | optional | the process serves the API only; no SPA is mounted |
| `MIDINERO_IDENTITY_ROLES` | optional | every identified login falls to the default role |
| `MIDINERO_IDENTITY_DEFAULT_ROLE` | optional | an identified, unmapped login is `ReadOnly` |
| `MIDINERO_IDENTITY_ANONYMOUS_ROLE` | optional | a request with no login header is `Admin` |
| `CODEX_HOME` | optional | `~/.codex` while the external profile is selected; without a usable source, chat creation/model requests and session writes answer 503; stored-history GETs remain available |
| `MIDINERO_PYVISOR_BASE_URL` | optional | the `pyvisor` sandbox cannot be chosen |
| `MIDINERO_SANDBOX_DIR`, `MIDINERO_SANDBOX_DENO` | set by the image | the checkout's `sandbox/` and its vendored Deno; without them `pyodide` cannot be chosen |
| `MIDINERO_MIGRATE_ON_START` | optional | the entrypoint migrates (set `0` to do it yourself) |

`backend/tests/test_deployment_config.py` pins the one path that differs
outside a working copy: **the `.env` path is computed relative to the module**
(`parents[2]/.env`), which inside the image — and inside a desktop bundle — is a
path that need not exist.

`.env.example` carries the same list next to each variable's own comment, and
Settings › System shows every non-secret setting live, with where its effective
value came from. No secret is served there under any role: the Codex credential
is reported only by its mode, and a connection URL is masked.

### Two ways configuration arrives: a checkout, or an application directory

Everything above describes what a setting *is*. This says where the process
finds it: there are two answers, and the app decides between them rather than
assuming the first (#0311).

`app/config.py` resolves its `.env` from its own file location — `parents[2]`,
the repository root. That is right in a checkout and wrong in a desktop bundle,
where the same path is *inside* the bundle: not writable, not the user's, and on
macOS not preserved across an upgrade. `app/appdir.py` is the second answer.

| Running as | Database | Settings file | Decoder artifacts |
|---|---|---|---|
| a checkout | `midinero.db` beside it | `settings.json` beside it | `backend/vendor`, `backend/.build` |
| a bundle | `<app dir>/midinero.db` | `<app dir>/settings.json` | the payload's own `decoder/`, read-only (#0313) |

**Which one is in force is not guessed.** `MIDINERO_APP_DIR` names the directory
outright and the desktop launcher sets it. Without it the choice is made by a
marker a bundle cannot accidentally have — the repository's own `Makefile`
beside a `backend/pyproject.toml` — *and* by that directory being writable, so a
checkout copied somewhere read-only falls back rather than failing at the first
write. The per-user location is the platform's, because a desktop app that
invents its own is one the user cannot find, back up, or delete:
`~/Library/Application Support/midinero`, `%LOCALAPPDATA%\midinero`, or
`$XDG_DATA_HOME/midinero`.

**One source of truth per setting holds**, because the application
directory supplies *defaults*, never overrides: `MIDINERO_DATABASE_URL`,
`MIDINERO_SETTINGS_FILE` and `MIDINERO_DECODER_DIR` win where they are set.
Codex credentials stay in the selected Codex home; midinero-managed endpoint tokens stay in private files under
the application directory. Neither is stored in SQLite or returned to a client.

One consequence worth stating, since it is not visible from a checkout:

- **First run is a real event.** `python -m app.migrate` creates the directory
  owner-only, creates the database, and — only on a database it just created —
  adopts the machine's timezone into `local_timezone` rather than leaving the
  migration default `America/New_York`. That column is the app's single date
  basis, so leaving it would make the agent and the UI disagree about what day
  it is (#0190). An existing database is
  never re-adopted, so a deliberate choice survives the next start.

### How a value reaches a caller

`runtime_settings.current()` returns an immutable snapshot and is
**synchronous**, so `app/clock.py` — which every derivation asks "what day is
it" — does not have to become async. The snapshot is built from the row and
the settings file (#0425) and refreshed at three moments, and only three: once at startup (`bootstrap`), once at the start
of every admitted HTTP request (`RuntimeSettingsMiddleware`, pure ASGI so it never wraps
the SSE body), and immediately after a settings write.

Holding it still *within* one request is deliberate, not a caching compromise: a
chat turn keeps the budgets it started with rather than having its deadline move
underneath it mid-flight.

### Adopting stale environment variables, exactly once

A runtime setting has no environment variable, but a deployment's environment
or `.env` may still set the `MIDINERO_*` name of one (a model, a timeout). A
migration cannot read `.env`, so seeding the built-in defaults alone would
silently override that value — a change nobody made and nobody would see.

So the **first boot** that finds `env_settings_adopted_at` unset in the
settings file adopts, once, any such app-wide variable the deployment sets,
reading them directly from the process environment and the repo-root `.env`
rather than through the settings model (which carries no field for any of
them). It records that it ran in `env_settings_adopted_at`, which is what stops
the adoption from repeating or from overwriting a value since changed through
the API. `local_timezone` is per file and is not adopted: a new file's zone
comes from the machine at creation, and a set `MIDINERO_LOCAL_TIMEZONE` is
reported like any other stale variable.

After that, a stale variable that is still set is **reported, not obeyed**.
Every boot logs one warning per stale variable naming the setting, the stored
value in effect, and the ignored environment value, and the System tab shows the
same thing next to the stored value. It is a warning, not a failure — a leftover
`.env` line must not stop the app from starting.

### Who may change what

Stored settings are **operational state**, so `/api/settings/application`
follows the agent-tool toggles and is `@read_safe`: a ReadOnly viewer may pick a
model or tune a budget. The exceptions are
`local_timezone` (reported dates), `codex_home_owned` (credential selection), and
`desktop_port` / `desktop_token_required` (localhost access). They carry
`write_gated` in the registry; writes are refused for a ReadOnly requester with
the app's own 403, and the read
contract reports it as `editable: false` so the UI renders it read-only rather
than offering a control whose save would fail. See
[The gate is default-deny, and total](#the-gate-is-default-deny-and-total).

### The API, and the one rule it never breaks

One endpoint reads and one writes:

| Route | Purpose |
|---|---|
| `GET /api/settings/application` | every editable setting with its value, default, bounds, units, and whether *this* requester may change it |
| `PATCH /api/settings/application` | a partial `{name: value}` write, validated whole before any of it is applied |
| `GET /api/settings/system` | every **non-secret** setting, read live, with its effective value and source |
| `/api/settings/playbooks` | search, inspect and curate versioned procedures, with Admin-only publication |
| `GET /api/settings/memories` | the agent's remembered memories, read-only and paged (see [`ai-chat.md`](ai-chat.md)) |

Validation fails at the request — a bad IANA zone or a non-positive timeout
gets a 4xx that names the field — and a rejected write changes nothing
(including the valid half of its own payload).
The read contract publishes the default and the bounds per setting, so no client
hardcodes either and the two cannot drift.

**A settings response never carries a secret value, under any role.** The
Codex credential is reported only as `configured` or `not configured`, and by
its mode (API key or ChatGPT sign-in); there is no query parameter, role, or
build that reveals it. **A credential-bearing URL is masked before it is returned**:
the password becomes `***` so the host, port, and database name stay readable
and the credential does not (the login name is not a credential and is kept —
"which principal is this connection using" is one of the questions the System
tab exists to answer). The login→role map is not a secret but it is a list of
people's logins, so it is reported as a **count** of mapped entries and
never as names.

The System tab is read-only for every role and renders no control that writes.
It is visible to a ReadOnly viewer, whose trust boundary is the loopback bind,
and nothing about that choice depends on trust, because no secret is served to
either role. Above the raw settings it shows only the answers no single setting
gives: how wide the agent's reporting surface is, whether SQL financial queries
are available, and the one sandbox a chat turn actually gets — including, when
a selected Pyvisor is unavailable, why, and that chats then use the local
sandbox, and, when the local host is missing, that this is a configuration
error to fix with `make sandbox-fetch` (#0419).
What a setting already says (the anonymous role, the mapped-login count, the
bind) is reported once, as that setting's row with its source. The
`pyvisor_*` bounds keep their variable names but are labelled by what they
bound, since all but the poll timeout bound the local backend too.

## Single-user, no auth

`midinero` is a deliberate **single-user web application** with **no
end-user login and no user model**. There is no user-password store, login
session lifecycle, or user table. Desktop HTTP has a per-launch transport token
by default, with an explicit localhost-only opt-out described below. The request cycle is: one
user, one browser, one backend, one SQLite file. If the product later needs
real multi-user authentication, it is a **new, separate decision** — it will
not be retrofitted quietly here.

What the app *does* have is **authorization over proxy-asserted identity**
(#0183). The two are different questions: the perimeter
decides *who may connect*; the app decides *what a connected requester may
change*.

### The perimeter is the loopback interface

GitHub Releases publish a container image, but do not deploy it. Checkout and desktop launchers bind
`127.0.0.1`; the container binds `0.0.0.0` inside its network namespace and
requires the explicit perimeter acknowledgement described below. For checkout
launchers, **the loopback bind is the trust boundary**; a container's host port
mapping or trusted proxy must enforce that perimeter.
An unidentified request resolves to `Admin`, and what makes that safe is that
nothing off this host can open a socket to the port. Desktop launches additionally
require a per-launch access token by default (#0389).

### Container MCP access (#0480)

The image entrypoint marks the container launch. `app/main.py` mounts the exact
`/mcp` path and starts the SDK session manager in the same uvicorn lifespan.
`MIDINERO_MCP_ENABLED=0` suppresses both the transport and the Settings controls.
Desktop and checkout launches have neither surface.

Container Admins manage access in **Settings → General** (#0481). The dedicated
`/api/settings/mcp` status returns availability, token presence and an opaque
generation ID. The ID lets concurrent Settings clients reject
outdated actions and discard a replaced token after the ordinary database
revision event. Issuance requires the Admin role and a custom request header
that prevents cross-site forms from issuing a token. Issuance
returns a 256-bit random token once with `Cache-Control: no-store`. SQLite
keeps a SHA-256 verifier. The app-wide settings, system diagnostics, data
exports and live revision events carry neither the token nor its verifier.

The MCP transport refuses any request carrying Origin. It checks bearer syntax
before looking up the verifier, and compares the verifier in constant time
before handing the request to the SDK. The transport passes the generation and
effective role as the SDK session subject. Rotation retires the previous SDK
manager through its public lifespan and closes its streams. Admission reads
the committed generation under one lock, so a request cannot reopen a
superseded manager or inherit its session limit. After client confirmation, a
write rechecks the generation under its SQLite write lock. The deployment
perimeter still protects the regular API and SPA.
The [operator setup](../README.md#container-mcp-server-0480) covers proxy and
native-client configuration. [AI Chat](ai-chat.md#container-mcp-0480) covers the
shared tool runtime and client confirmation.

### Desktop localhost access

Electron generates a fresh 256-bit random token for every backend it starts,
including each one a file switch starts, and passes it to that child through
`MIDINERO_DESKTOP_TOKEN`, with `MIDINERO_DESKTOP=1` marking the desktop launch.
A token therefore never authenticates to a later backend (#0442). These are transient process credentials, never stored in the
database, placed in URLs, returned by the API, or logged. A desktop launch with
no token fails closed. `app/desktop_auth.py` gates every HTTP path before settings
refresh, identity resolution, routes and static files, including `/health`, docs,
report frames and the built SPA. The backend compares `X-midinero-Desktop-Token` in
constant time. Electron injects it into requests from the trusted application
window using `desktop/src/localhost.js`, and only after readiness is proven.

The readiness probe never carries the token, because the port is free between
`choosePort` closing it and uvicorn binding it, and another local process could
take it in that window. Each attempt instead sends a fresh 256-bit
`X-midinero-Desktop-Challenge` to `GET /health`. The middleware answers it, without
requiring the token, with `{"proof": HMAC-SHA256(token, "midinero-desktop-ready:" +
challenge)}`, and `waitForHealth` accepts only a matching proof. A listener that
answers without one fails the launch at once, so a substituted process neither
receives the token nor gets the window loaded (#0442). The challenge is honoured
only on `GET /health`; nowhere else does it stand in for the token.
External destinations and other windows never receive it, and the window's
session cancels every request that is not to the current backend origin or a
`data:`/`blob:` URL, so no rendered content reaches another host even without
the token (#0443); an external link opens in the user's browser instead. WebRTC,
which neither CSP nor that hook covers, is limited to proxied UDP, which the app
never configures. Sandboxed report
frames only receive authenticated GET access to their document and the bundled
`/report-runtime/` resources, not financial APIs.

At the bottom of General, **Localhost port** (`desktop_port`, default `0` for an
available automatic port) selects a port in `0..65535`; a fixed port must be free
or launch fails with a bind error. Changes apply after restarting the desktop
app. After migration, the shell reads the stored value through
`python -m app.serve --desktop-port` and checks availability on `127.0.0.1` before
starting the backend. It never changes the bind address or opens another listener.
**Require localhost access token** (`desktop_token_required`, default `true`)
can be turned off to allow browsers and other programs on this computer full
access without a token. Changing that checkbox takes effect immediately, including
re-enabling it; Electron keeps sending its token and proving readiness by
challenge in both modes. Both settings
are app-wide, in the settings file rather than any database (#0425), so no file
the user opens can change the port or turn the token off. They have no
environment adoption, and require
write access from the authenticated Electron window. The middleware marks each
request as a desktop client only when it carries the valid per-launch token,
even when tokenless access is allowed. Browser requests receive both descriptors
with `editable: false` and `disabled_reason: "Available only in the Electron
desktop app."`; direct browser writes are also refused with 403. User-agent
strings do not establish desktop identity. These desktop preferences do not
affect the host, port or identity rules of checkout and container launches.

This protects against clients without the launch credential. It is not a
boundary against malicious processes running as the same OS user, which may
read process memory or the user's database file directly.

### Identity headers are kept, and unadvertised

A proxy in front of the app may assert a login, and the backend reads exactly
two headers:

| Header | Used for |
|---|---|
| `X-Tailscale-User-LoginName` | the role lookup only — never persisted, logged, or returned |
| `X-Tailscale-User-DisplayName` | the name shown in the title bar |

The names are inherited and are not a claim that Tailscale is involved. Nothing
in the product depends on this path and no document here describes a deployment
that uses it, but it works, and removing it would mean re-deriving an
authorization model the first time one is wanted. It costs one middleware that
resolves an absent header to the anonymous role, which is what already happens
on every local request.

Those headers are trustworthy **only behind a proxy that strips the inbound
ones**. Anyone who can open a socket to the backend directly can write them by
hand — which is the same fact the loopback bind already turns into "nobody
can".

### Two roles, held in configuration

```
MIDINERO_IDENTITY_ROLES=someone@example.com=Admin, guest@example.com=ReadOnly
MIDINERO_IDENTITY_DEFAULT_ROLE=ReadOnly
MIDINERO_IDENTITY_ANONYMOUS_ROLE=Admin
```

- **Admin** — may do everything the app does.
- **ReadOnly** — may inspect and analyze everything, but may not alter
  **financial records or scheduled bills/deposits**.

**Two questions, two settings, failing in opposite directions on purpose.**
`MIDINERO_IDENTITY_DEFAULT_ROLE` answers *"an identified login the map does not
name"*; `MIDINERO_IDENTITY_ANONYMOUS_ROLE` answers *"a request with no login at
all"*. The first is `ReadOnly`, so a forgotten map entry costs somebody their
write access and never grants it. The second is `Admin`, the deliberate
fail-open rule for a single-user app whose real perimeter is the loopback bind
rather than the header — it is what keeps `make dev`, `pytest`, and the browser
e2e suite working with no configuration and no login step, in *every*
environment, including a proxied one where the proxy could not supply an
identity. Map matching is case-insensitive and whitespace-trimmed, and an empty
map is valid. Both settings are parsed at boot, so a misspelled role is a
startup failure rather than a surprise at a request.

**The anonymous fail-open is a default, not a rule** (story #0193). A deployment
that wants an unidentified request to degrade to reading sets
`MIDINERO_IDENTITY_ANONYMOUS_ROLE=ReadOnly`, and the same request resolves to
`Anon ReadOnly` with no write capability. Know the trap before setting it: a
local `make dev` run, `pytest`, and the e2e suite send no headers either, so
that value makes them read-only too. The anonymous display name always names the
role it resolved to — `Anon Admin` or `Anon ReadOnly` — because the anonymous
case is the one where a missing button has no login to explain it, and a viewer
who can see which role they got can tell a configuration choice from an outage.

**Nothing about identity is persisted.** No user table, no session, no
per-action attribution, no column on any existing row. The role is derived per
request from a header and the configuration, used to allow or refuse, and
discarded.

`app/identity.py` holds the whole derivation — `Role`, `RequestIdentity`, and
`resolve_identity(login, display_name, role_map, default_role)` — as a pure
function with no I/O, tested to 100%. `GET /api/identity` returns the display
name, the role, and whether an identity was asserted; nothing else.

### The gate is default-deny, and total

`app/authz.py` installs two things in `app/main.py`:

- `IdentityMiddleware` — resolves the identity **once**, at the request
  boundary, onto the request scope, so no route parses a header.
- `enforce_read_only` — an **application-wide dependency**. FastAPI attaches it
  to every path operation on the app, including routers included later, and
  solves it *before* the route's own dependencies. A refused request therefore
  never opens a database session and never reaches the handler body.

Every route is classified **read-safe** or **protected write**, and the default
is *protected write*. A handler is read-safe only by carrying the marker:

```python
@router.get("")
@read_safe
async def list_accounts(...): ...
```

**The gate is deliberately not derived from the HTTP method.** The app's verbs do
not track its semantics: `POST /api/ledger/search` and
`POST /api/ledger/search/label-selection` are reads, `POST
/api/chat/sessions/{id}/messages` starts a conversation turn, `DELETE
/api/chat/sessions/{id}` only archives a transcript, while `POST /api/labels`
genuinely mutates. A verb-derived gate would refuse legitimate reads and — the
expensive half — silently admit any future mutating `GET`.

Default-deny is what makes a *forgotten* route a visible refusal instead of a
silent grant. **A new route is a protected write until someone declares
otherwise**, and `backend/tests/test_authz_routes.py` enumerates the live
application's routes against a recorded classification, so a new route cannot
land until its classification is reviewed in that file's diff.

A ReadOnly requester's protected write gets `403` with a short message that
names the restriction and discloses no login, header, or configured value.

**The static mount is the one exemption, and it is deliberate.** The
application-wide dependency reaches every *path operation*; a Starlette `Mount`
is not one, so the built frontend (`app/spa.py`) is outside the gate. That is
the behaviour wanted: a ReadOnly viewer must be able to load the application,
and the bundle is inert — it carries no data and grants nothing. Every request
the loaded app then makes is an ordinary API request the gate does cover, and
`tests/test_spa.py` asserts both halves: a ReadOnly requester loads the shell and
its assets, and the mount answers nothing under a reserved API prefix.

**Operational persistence is not a protected write.** Chat sessions, messages,
turns, tool audits, agent memories, grant *denial*, and the agent-tool settings
row all remain available to ReadOnly — none of them is a financial record or a
scheduled bill/deposit. Approving an agent financial mutation
(`POST /api/chat/grants/{id}/approved`) is protected; denying one is not.

The chat agent is the app's other door to the same tables, and it is gated at
the build: a ReadOnly turn's agent is constructed with the financial-write tools
**absent**. See [`ai-chat.md`](ai-chat.md) § *Role-gated tool build*.

### The bind address is a decision, not a default

An unidentified request is `Admin`. That is safe exactly as far as the app is
unreachable, so the bind is checked: unchecked, a single `--host 0.0.0.0` typed
for convenience would hand full write capability to the local network with no
error, no warning, and no line in any log (#0307).

`app/bind.py` is the check, and it is a pure derivation with no settings import
and no I/O. `app/config.py` calls it while the settings are built, so the
refusal happens before anything serves:

| Bind | Anonymous role | Result |
|---|---|---|
| loopback (`127.0.0.0/8`, `::1`, `localhost`) | either | allowed, silently |
| anything else | `ReadOnly` | allowed, silently — the capability is gone |
| anything else | `Admin`, `MIDINERO_BIND_BEYOND_LOOPBACK=1` | allowed, **logged at every boot** |
| anything else | `Admin`, unacknowledged | **refused at boot**, naming both ways out |

The two ways out are deliberately not interchangeable.
`MIDINERO_IDENTITY_ANONYMOUS_ROLE=ReadOnly` removes the capability, so nothing
has to be trusted for the result to be safe.
`MIDINERO_BIND_BEYOND_LOOPBACK=1` asserts that something in front of the bind is
the perimeter — a container port published on `127.0.0.1`, a reverse proxy that
asserts identity. That is a fact about a network the process cannot see, so it
is accepted and then said out loud: `app/main.py` logs it at every boot and
Settings › System reports the bind, the port, and the acknowledgement.

A name is resolved only if it is one of a small list of loopback names
(`localhost` and friends). An unrecognized hostname is treated as **not**
loopback: a DNS answer is not a property of this configuration, and a name that
resolves to loopback today can resolve elsewhere tomorrow without anything here
changing.

`python -m app.serve` (`app/serve.py`) is the one place that turns
`MIDINERO_HOST`/`MIDINERO_PORT` into a listening socket, which is why the
container entrypoint calls it rather than passing its own `uvicorn --host`: a
flag typed by hand can disagree with what was validated, and a setting cannot.

> **Any reverse proxy in front of the app that does not strip `X-Tailscale-*`
> reintroduces exactly the spoofing the header path assumes away.** If you add
> one, it must strip the inbound headers before forwarding, or the header stops
> meaning "the proxy said so" and starts meaning "somebody typed it".

The browser role model has no login page, user
model, per-user data scoping, action attribution, sharing, or third role.

## Derivation functions

The architecture's core doctrine is: **derivations are pure functions, unit
tested.** The MS Money importer demonstrates the patterns used by the app's
money derivations:

- **Liveness** — `app/mnymoney/schema.py::liveness()` derives "is this series still
  active" from posted history versus cadence, because Money's own flags go stale.
- **Typical cost** — recurring estimates prefer
  (last-12-month average → lifetime average → scheduled amount).
- **Pending vs committed** — the distinction between `mny bills` (scheduled,
  committed) and `mny recurring` (posted, actual) is a real domain model.

These are **pure derivation functions** in the app that take inputs and return
values, exactly as `app/money.py` demonstrates.
They deliberately must **not** import I/O layers, so they are trivially tested
and can be re-verified whenever the Money source data changes.

The spending/inflow comparison is `app/budget.py` and the Budget page,
described above. `app/spending.py` is a pure helper that only its unit tests
call; no route or reporting path uses it. Budget uses each record's
one label, retains an explicit Unlabelled row even at zero, excludes transfers,
and separates dated one-time amounts from the recurring rate. Persisted catalog
visibility affects chart/table presentation, never financial totals. Exact
response bounds, label scope and direction survive drill-down and bulk selection.

Two things sit near this doctrine without satisfying it, and are called out
rather than quietly tolerated:

- **Prompt-shaped helpers in I/O modules.** `app/agent.py::temporal_context()`
  is derivation-shaped but lives in an I/O module and reads `settings`, because
  its only consumer is the system prompt. Tool contracts, rather than that
  prompt, are the model-visible source of SQL schemas, limits, and parameter
  semantics. The helper is not a domain derivation.
- **The SQL twins.** Two small rules have a second implementation in the
  curated views of `app/reporting.py`: the HELOC derivations of `app/heloc.py`,
  and the effective-amount rule of `app/recurring.py` (an override, else the
  series amount, else what a resolved occurrence recorded). The forecast is not
  one: `agent_reporting_forecast` is materialized from `build_forecast`. The
  twins are not pure and not
  unit-tested at 100%, so each is changed in lockstep with its Python original
  and reconciled by an integration test
  (`tests/test_occurrence_overrides_integration.py` for the second).

## Credit cards as a forecast line

The Cash Flow Forecast (`app/forecast.py`) treats a **credit card** as a real
cash line, not a static number. Each card carries optional statement-cycle
fields — `statement_close_day` / `payment_due_day` (day-of-month, 1–31; days
1–28 are exact, 29–31 map to the **last day of the month** so a month-end card
configures 31) — plus the **bank-reported statement
balance** (`statement_balance`, from the QFX `LEDGERBAL`, and its
`statement_balance_asof`, the `DTASOF`). A card with all three is projected as
**two statement-payoff payments** (`app/forecast.cc_payoff`, pure, 100%
unit-tested): `Payment1 = max(0, owed_at_last_close − paid_since_close − scheduled_payments)`
(the current bill's still-unpaid, unscheduled portion, due the next payment-due
day) and `Payment2` is the rest, due the following due day.

**Posted vs scheduled** decides what is left to model. `paid_since_close` counts
only credits **posted** — dated on or before today — because those are the ones
the bank has already applied. A credit dated *after* today is a payment the user
has **scheduled** (a transfer's card leg, say); it is real money already on the
calendar whose bank side is projected on that account's own line, so modeling it
again here would draw the same payment twice. Scheduled payments therefore
reduce what the card still projects:
`remaining = max(0, current_owed − scheduled_payments)`, `Payment1` clamps to
`remaining`, and `Payment1 + Payment2 == remaining`. Scheduled payments settle
the current statement first; only the excess reduces the following payoff
(#0393). Covering the current statement leaves the next statement's payoff on
its following due date. A card the user has scheduled in full projects
**nothing**, and its daily line stays flat at 0. A
zero half emits no row at all (never a phantom $0.00 "Card payment"). The anchor
is the QFX-reported balance (Chase nets out early payments), not the
ledger-derived balance. The synthetic payments are
`kind="credit_payment"` rows with a reserved item-id range so they are
display-only in the grid (no Skip/Hide) and never collide with recurring series
or register-entry ids. A card without those fields keeps the flat current-day
balance. A configured card's chart line starts at 0 and steps downward by each
remaining payment as cumulative projected cash outflow; the "All
accounts" aggregate sums every selected account, and **credit cards are selected
by default** alongside bank accounts, so a card's payoff is in the net line
unless the user turns it off. The default span is **90 days**. (A known
simplification: the *unscheduled* portion of a payoff still pays the card down
on the card line without a matching bank drawdown — only payments the user has
actually entered move a bank account.)

The **Cash net of credit card debt** checkbox requests `payoffs_today=true`
from `GET /api/forecast`. It moves both modeled payoff dates to the app's
current day in the chart and grid. Future register payments stay on their
entered dates and still reduce the modeled amounts. If the requested span starts
after today, the modeled outflows carry into the opening balance and the grid
shows only transactions within the span. The checkbox is off by default.

## The HELOC account

A home-equity line of credit is both a **debt** and a **source of available
credit**. Modelling it as a bank account reverses the meaning of its balance;
modelling it as a credit card loses the lender facts needed to understand the
next payment and the payoff. `heloc` is therefore its own account kind, built
around one rule: **three sources, never blended.**

| Source | What it owns | Where it lives |
|---|---|---|
| Ledger facts | the signed balance, and every draw, payment and zero-dollar rate-change row | `ledger_entries`, `opening_balance` |
| Account terms | credit limit, current annual rate | `accounts.credit_limit` / `accounts.interest_rate` |
| Lender-reported facts | amount due, due date, payoff (and its through-date), YTD and prior-year interest, late fees — all *as of a stated date* | `heloc_snapshots` |
| Derivations | amount owed, available credit, utilization | `app/heloc.py` (pure, 100% covered) |

The derivations are exactly:

- `amount_owed = max(0, -balance)` — the **only** place the debt becomes
  positive, and only ever shown under the label "Amount owed";
- `account_credit = max(0, balance)` — its complement, so an overpayment is
  named rather than hidden by the zero floor;
- `available_credit = credit_limit - amount_owed` — `None` without a recorded
  limit (midinero does not guess a facility's line), and deliberately **not**
  floored at zero, so an over-drawn line reports negative availability;
- `utilization = amount_owed / credit_limit * 100`, to three decimal places —
  `None` at an absent or zero limit rather than `0`, `100`, or an infinity.

Two boundaries keep absent data from becoming false data. A lender-reported date
at or before `LENDER_DATE_FLOOR` (1970-01-01) is a **sentinel**, not an
obligation — the observed export writes `01/01/1900` for a payoff date that does
not exist — and is normalized to `null` at the request boundary. A snapshot is
**stale** once it is more than `SNAPSHOT_STALE_AFTER_DAYS` (45) days old; the
UI marks it, and a stale snapshot never suppresses the current
transaction-derived balance.

`GET /api/accounts/{id}/heloc` composes the view without merging the sources:
`account` and `derived` (ledger + calculations), `snapshot` (the latest lender
report, or `null` — never a zero-filled placeholder), and `snapshot_stale`.
`POST /api/accounts/{id}/heloc/snapshots` records new figures atomically: terms
update in place through the account boundary, the dated figures **append** a new
snapshot, and a validation failure leaves neither changed. The account page
(`HelocSummary.vue`) labels each panel with the source its numbers came from,
and states plainly that midinero does not calculate accrued interest, how a
payment splits between principal and interest, or a payoff schedule. It renders
as a **disclosure above the ledger**: collapsed by default to a single row
carrying one headline figure per source (balance, availability and utilization,
amount due with its date and stale marker) — each still under its source chip,
because compact must not mean unattributed — and expanded, on a toggle persisted
in `localStorage` under `midinero.helocDetailsExpanded`, to the full three-panel
breakdown.

**The chat agent sees the facility, not just the account** (story #0180).
`list_accounts` / `get_account` carry `credit_limit` and `interest_rate`
alongside the signed balance — `null` on other kinds and when unrecorded, so the
model cannot invent a line. `query_financial_data` reads the derivations from
`agent_reporting_accounts` rather than dividing balances itself, and the dated
lender figures from `agent_reporting_heloc_snapshots`. Account identifiers stay
unreachable and the model reaches no base table.

**Out of the MVP, deliberately:** collateral, draw and repayment phases,
amortization, payment allocation, benchmark-plus-margin rate formulas, accrued
daily interest, and payoff projection. A HELOC is also not part of the Cash Flow
Forecast — `list_bank_accounts` and `list_credit_accounts` exclude it, so the
facility appears in balances and reporting but projects no line.

## AI chat agent: approval tables & rendered HTML

Four frontend presentation contracts govern how chat history, the agent's work,
write approvals, and message replies are surfaced, and all four are enforced end to
end:

- **Full history, bounded sidebar.** `/chat-history` is the complete chat-session
  index and opens a selected conversation in the global slide-out
  panel. The left navigation links to that page as **Chat History**, while its
  inline Chats group is only a newest-first quick-access list of the six most
  recently updated sessions. Both surfaces derive from the shared chat store,
  which reloads after session creation, deletion, and completed turns. The
  history index is a table of title, exact persisted-message count, created and
  last-activity timestamps, and the web-search/data-access capability states;
  the message counts are returned with the session list through one grouped
  repository query rather than loading every transcript.

  The panel's message composer grows with wrapped or pasted text, up to eight
  lines or 30% of the viewport height, then scrolls internally. Enter sends and
  Shift+Enter inserts a new line. The composer remains editable during a reply
  so the user can draft a follow-up.

- **Approval change tables.** Every write tool's `approval_request` carries a
  structured `changes` payload — `{ "columns": [...], "rows": [[...]] }` — so the
  browser renders the pending change as an **HTML table with column headers**
  instead of a wrapping line of prose. `backend/app/agent_tools.py` produces it
  via each tool's `describe_table` hook and always falls back to a one-column,
  one-row table holding the description, so **every card is a table even for a
  single change**. Tools with enumerable changes emit real columns —
  `update_ledger_entry` → `Field/Before/After`, `set_labels_batch` →
  `Amount/Target/Before/After` with signed USD amounts and one replacement/clearing
  row per target. `ChatPanel.vue` renders the table, with a `Change`-column fallback.
  Only the exact selected before/after label writes execute.

- **Work never renders as the answer.** Intermediate agent activity and the final
  reply are separate channels, not two shapes of the same text.
  `chat_service._stream_tokens` yields `(calls_tool, text)` tuples so
  `run_agent_response` can tell a tool-driven working generation from the
  answer; working text streams as a "Working" bubble — `subturn_start`, then
  `{type:"token", subturn, text}`, then `subturn_result` with its one-line
  summary. The assistant message persists that trail on its
  `activity` column, and `stores/chat.ts` hydrates it into `subTurns[]` rendered
  by `ChatSubTurnBubble.vue` — a collapsed, muted step card, click-to-expand for
  the structured detail (working text, or `tool`, `kind`, and `args`
  pretty-printed as JSON), with
  a `query_financial_data` call reporting its result size in the outcome line
  (`Completed (N rows)`). **An activity bubble never becomes a `chat_messages` row**:
  the terminal `done` response writes the assistant row. On a provider
  interruption (#0341), a bounded response explicitly marked as incomplete
  saves completed read/write evidence without replaying tools or
  making another model call. Its `provider_failure` activity entry preserves
  the interruption in history and the UI; unfinished model prose is excluded.

- **Sanitized Markdown and fenced HTML in replies.** The agent is encouraged to present
  tabular data, lists, and other structured responses by wrapping the markup in
  a fenced ```html … ``` block rather than prose. `frontend/src/utils/chatHtml.ts`
  extracts those blocks and parses surrounding assistant Markdown with `marked`
  (GitHub-flavored tables, emphasis, lists and code). Both outputs pass through
  **DOMPurify** with an allowlist of static text structure — headings,
  paragraphs, lists, tables, inline emphasis, code and links — before rendering.
  No element or attribute that loads a resource survives (`img`, `srcset`,
  `background`, `link`, `style`, SVG, media), nor `class`, `id`, `data-*` or
  ARIA attributes, so a reply can neither fetch a URL nor imitate the app's
  controls. A link keeps its `href` only for an absolute `http(s):` or `mailto:`
  URL and gets `rel="noopener noreferrer"`; following it still takes a click
  (#0443). Raw HTML outside an
  explicit HTML fence remains literal; Markdown images show only their alt text
  without fetching resources. User messages remain escaped plain text. Stored
  replies and streaming updates use the same renderer, and incomplete HTML
  fences stay hidden while streaming (#0345). Sanitization runs at the edge, in the
  frontend, **before** `v-html`, so untrusted markup never reaches the DOM
  unsanitized. The system prompts (both personas) instruct the model to assume a
  **~500px-wide** view, keep blocks narrow and self-contained, and never emit
  scripts/handlers/iframes/external resources or any dynamic content — only
  static, safe HTML (headings, paragraphs, lists, tables).

## Pre-1.0: no backwards compatibility guarantee

Until this project reaches version **1.0**, nothing is frozen. We deliberately
maintain **no** backwards compatibility, and we are *happy* about it:

- **Database schema** — we can drop and recreate the schema, and throw away
  the Alembic migration history, at any time. Data persistence is not a
  promise before 1.0.
- **Contracts and seams** — API request/response shapes, import/export
  formats, DB row layout, and internal module boundaries are all subject to
  breaking change without notice or migration.

The rationale: work spent preserving stability before 1.0 is mostly waste,
because we are still discovering the right shape of the domain. We optimize
for fast, honest iteration over stability. The price we accept is that anyone
— or anything relying
on the current schema or contracts may need to rebuild on a breaking change.
That is expected and encouraged, not something to apologise for.

This guarantee carries an obligation: keep the surface *small* and the schemas
*cheap to regenerate*. A schema that is cheap to destroy is cheap to improve.
**Version 1.0 is the moment the stability commitment begins** — until then,
prefer the clearly-correct redesign over the minimally-invasive patch.

### The rule inverts at v1.0

**After v1.0 the database is one SQLite file on somebody else's machine**: it
cannot be regenerated, cannot be inspected, and cannot be dropped and rebuilt. Every revision from then on is
forward-only against a file nobody will ever see, and Alembic's SQLite batch
mode — which recreates a table from its *reflected* definition — will be doing
it. A revision that loses a column will lose the only copy of it.

So three things have to be in place before v1.0 is declared, not after: the schema is compared
back against `Base.metadata` on every run
(`tests/test_migrations.py`), `app/schema_version.py` refuses to serve a
database behind *or* ahead of head, and a migration path that can extend rather
than replace the baseline exists and is exercised. Declaring v1.0 is the
decision that stops this section applying to the schema; nothing else does.

## UI theme & design tokens

The frontend (`frontend/src/styles/theme.css`) styles itself on a light-blue-
and-white base with orange accents through **CSS custom properties** declared
on `:root` — the light-blue/white + orange palette is a deliberate, single
source of truth that components consume rather than hardcoding hex values.

Shared surfaces use `--color-surface` (`#e8eef5`), including the sidebar,
title bars, cards, dialogs, menus, table headers and chat surfaces, against the
white workspace (`--color-bg`).
Secondary text uses the muted blue `--color-text-muted` (`#3d5473`), including
the title-bar identity and ledger total label.

- **Token groups** — `--color-*` (primary blue, accent orange, neutrals,
  semantic danger), `--radius-*`, `--space-*` (4px steps), `--shadow-*`,
  `--font-*`, and `--focus-ring`. Typography is `--font-sans` (macOS-native
  **Avenir Next** with an `-apple-system` fallback — a zero-dependency, local
  single-user choice) plus `--font-mono` (macOS-native **Menlo**) for money and
  numeric columns (ledger amounts, account balances) rendered with
  `tabular-nums`.
- **Shared `.mn-*` classes** — a BEM-style set, consumed rather than
  re-declared per component. No CSS framework.
  - *buttons* — `.mn-btn` plus `--primary`, `--primary-outline`, `--accent`,
    `--danger`, `--danger-solid`, `--ghost`, `--ghost-danger`, `--pill`, `--sm`.
    The base footprint is `5px 9px`.
  - *forms* — `.mn-field`, `.mn-input`, `.mn-input--block`,
    `.mn-input--invalid`, `.mn-error`.
  - *surfaces* — `.mn-card`, `.mn-table`, `.mn-menu`.
  - *grids* — `.mn-grid-head-cell`, `.mn-grid-align-end`,
    `.mn-grid-align-center`, `.mn-grid-table`, `.mn-grid-resizer` (#0438),
    `.mn-grid-frame` and `.mn-grid-chooser*` (#0439), and
    `.mn-sr-only` for a visually hidden header label (#0436).
  - *page chrome* — `.mn-page-title`, `.mn-section-title`,
    `.mn-section-title--flush`, `.mn-title-bar`, `.mn-page-body`.
  - *dialogs* — `.mn-overlay`, `.mn-overlay--top`, `.mn-dialog`,
    `.mn-dialog--sm`, `.mn-dialog--lg`, `.mn-dialog-header`, `.mn-dialog-body`,
    `.mn-dialog-actions`, `.mn-dialog-close`.
- **Title-bar actions are composed, not repeated** — every view's
  `.mn-title-bar` ends with a single `<TitleBarActions />`, which renders the
  requester's display name (and a *Read only* badge when the role is ReadOnly)
  immediately left of the chat toggle. Views do **not** drop in a bare
  `<ChatToggle />`: ten copies of a two-element ordering is nine chances to get
  it wrong, and a new view gets both, in the right order, for free. The name is
  visually subordinate to the page title, truncates rather than wrapping, and is
  plain text — the privacy toggle masks monetary amounts only, never the name.

  **The identity indicator is required on every view**, without exception. Which
  mode the app is in must not be legible on some screens and mysterious on
  others: a missing New Account button is explained by the badge or it is a bug
  report. Because the block is composed, every view has the chat toggle along
  with the name.
- **Write affordances consult one flag** — a control that alters a financial
  record or a scheduled bill/deposit is gated on the identity store's
  `canWrite`, and is **hidden** rather than disabled. A disabled control still
  advertises a capability the viewer will never have. The exception is a control
  whose removal would collapse a table cell or leave a confusing gap in an
  action row: that one is disabled and carries `READ_ONLY_TITLE`
  (`frontend/src/utils/readOnly.ts`) so the absence is explained. Where a whole
  action *column* disappears, its grid track goes with it, so no empty gap is
  left behind.

  **What decides the gate is the write, not the neighbourhood.** A control earns
  `canWrite` when it performs a protected write, never because it sits in a row
  of actions that mostly do. Filtering, sorting, chart interaction, and every
  other view-local control stay available to ReadOnly — taking a read affordance
  away to protect a write that does not exist makes the mode worse, not safer.
  The forecast grid holds both cases side by side: **Skip** changes a scheduled
  bill/deposit and is gated, while **Hide/Show** writes nothing — the hidden set
  lives only in the forecast store — and is a view filter, so it is not.

  **A navigation affordance to a fully gated group goes with the group.** Where
  a tabbed view's whole panel is `canWrite`-gated, its *tab* is absent for a
  ReadOnly viewer rather than present over an empty panel (#0196) — Settings
  drops the Imports tab entirely, while Labels keeps its tab and its list and
  loses only the editing controls inside it. A tab that opens onto nothing reads
  as a broken page; a tab that is not there reads as a mode.
- **Zebra-row rule** — tables use alternating row backgrounds. A **virtualized**
  table (e.g. the ledger) must stripe by **absolute index parity**
  (`(startIndex + i) % 2`), never `:nth-child`, because `:nth-child` parity
  depends on the rendered window and shifts while scrolling. A plain (non-
  virtualized) list may use `:nth-child(even)`.
- **Data grids share one column model (#0435)** — every data grid (Ledger and
  its comparison rows, Ledger search, Bills, Accounts, Forecast and Chat
  history) declares its columns once, as
  `GridColumnDef`s: an id, a label, a default and a minimum width, an optional
  flex share, an alignment, whether the column is fixed at an edge (Ledger's
  and Search's selection checkbox: never moved, hidden or resized), and whether
  it is always shown (Bills' and Accounts' Actions: movable, never hidden). The
  header, every row and the CSS track list derive from that list through the
  pure `resolveColumns` in `frontend/src/utils/gridColumns.ts`, so a header and
  its rows cannot drift apart; `components/grid/` renders them
  (`useGridColumns`, `GridHeaderCells`, and `GridCells`, which renders one named
  slot per column id). Header and rows share a minimum width — every column's
  floor plus gaps and padding — so when the columns are wider than the frame,
  the **frame** scrolls sideways with its sticky header, and the page itself
  never does; when the frame is wider, the flexible columns share the spare
  space. A `<table>` grid is drawn as grid rows (`.mn-grid-table`) so its header
  and rows share the same tracks. Each grid's saved layout comes from the open
  file (`stores/gridLayouts.ts`, loaded before the app mounts, so a grid never
  draws its defaults first; a desktop file switch reloads the window and so
  loads the new file's layouts) — see the configuration split for why it is
  per file. **Resizing (#0438):** every movable column's header cell ends in a
  divider (`role="separator"`, focusable) that the user drags, double-clicks to
  reset, or steps with Left and Right in 16px steps. A drag previews the width
  in the composable, so the rows follow at once, and saves one layout on
  release; arrow keys save once they go quiet. A resized column becomes a fixed
  pixel track at no less than its minimum, the others keep sharing the spare
  space, and a grid made wider than its frame scrolls rather than squeezing.
  **The column chooser (#0439):** a `Columns3Cog` button labelled "Choose
  columns" sits at each grid's top-right corner (`GridColumnChooser.vue`; in a
  `GridFrame` where the frame is itself the scroll container), outside the
  horizontal scroll, over a 36px gutter track that ends every grid's track list
  so it never covers a header. Its native modal dialog lists the movable
  columns in their current order with a show/hide checkbox, a drag handle
  (pointer events, no library) and move-up/down buttons; at least one column
  stays visible, and an always-shown column's box is locked on. Save writes
  the order and hidden ids, keeping widths; Cancel and Escape discard; *Reset
  to default* deletes the grid's saved layout. Like WorkflowHelp it traps
  Tab and returns focus to its button. Hiding or moving a column changes only
  what is drawn: filters, totals, running balances, selection and masking are
  unaffected.
- **Forms & validation** — native HTML constraint validation only
  (`required`, `type`, `step`); `<form novalidate>` is **not** used, and browser
  validation bubbles plus the `:user-invalid` pseudoclass handle errors. This is
  a deliberate zero-dependency stance.

Assistant chat messages retain the provider's structured URL citation spans in
nullable JSON `chat_messages.web_citations` (#0335), separate from the activity
trail. History reads and final SSE frames expose their URLs, titles and span
indices. The chat panel shows deduplicated sources under the answer using the
chat HTML sanitizer for URLs and normal escaped text for titles.

Budget (#0364) is a core view alongside Cash Flow, and agent reports have a
main-area viewer ([Report document storage](#report-document-storage)). Both use
the one shared label classification, SQLite storage, desktop isolation and
financial-read authorization.

## Non-goals

This foundation explicitly does **not** include:

- Authentication or multi-user support.
- Import-driven opening-balance *reconciliation* — each account has a simple
  client-side opening balance, inferred on first import and editable, and it is
  not reconciled as deeper history is imported. (Occurrence-level reconciliation
  against recurring series *does* exist: `ReconciliationDialog.vue` and
  `ledger_occurrence_links`.)
- Multi-currency support or multi-currency reporting.
- Undo, versioning, or an audit trail for ordinary UI edits. Cross-account bulk
  mutation *does* exist — `app/api/ledger_search.py` replaces or clears the label on
  every row of a search result in one request, and `stores/ledgerSearch.ts`
  keeps that search alive across navigation — but it is deliberately narrow: it
  mutates **labels only**, never amounts, dates, payees, or accounts, and there is
  no way to undo it other than running the inverse operation. Widening bulk edit
  to money-bearing fields would need the undo story first.
- A general query editor. The agent's read-only SQL tool
  ([Layering](#layering)) answers ad-hoc questions; there is no user-facing SQL
  surface. Report tools use that authorized read path; the report viewer is not a SQL editor.

### Report document storage

`app/reports.py` reviews a document before calling the repository to append it.
Each active chat session owns at most one `chat_reports` row; immutable
`chat_report_revisions` retain the newest 50 accepted revisions. Each document
is limited to 1,000,000 UTF-8 bytes and its optional title to 200 characters.
SQLite checks the byte count against the stored content. A conditional update
claims the caller's expected revision atomically; concurrent or stale writers
receive a conflict. Review refusal leaves the accepted revision unchanged.
The caller owns commit/rollback. Data-capable agents register the four report tools described in
[`ai-chat.md`](ai-chat.md). They are autonomous session artifacts, available to
ReadOnly users, and share the exact tool audit with a separate `report`
kind (#0370). Their bounded render feedback reports `not_rendered` when no
browser answers. The main-area viewer posts matching browser diagnostics (#0371).

`GET /api/chat/sessions/{session_id}/report/revisions/{revision}/frame` reads an
active session's stored revision and applies the current review again. Its
trusted wrapper embeds escaped report HTML in `srcdoc`, under both the HTTP
`sandbox allow-scripts allow-modals` policy and the inner iframe sandbox.
Neither frame receives `allow-same-origin`, top-navigation, forms or popup
permissions. The wrapper's `frame-src 'none'` blocks the inner document's
navigation before a request reaches the network. Inline code/styles and
`data:` images/fonts are permitted; external resources, connections, workers,
media, objects, manifests and form submission are blocked. Only the explicit
app-origin `/report-runtime/` path may supply local runtime resources.

`frontend/report-runtime.plugin.ts` builds ECharts from the locked package,
the report CSS, and the `mn` bridge into a runtime manifest with versions and
SHA-256 digests. Vite serves those same bytes in development; the built SPA
ships them inside the desktop payload. Runtime responses carry permissive CORS
for opaque report origins and `nosniff`; unknown runtime paths return 404.
`utils/moneyFormat.ts` holds shared formatting/masking without importing app
stores. The bridge receives mask/channel configuration before report scripts
and relays bounded diagnostics through the trusted wrapper. The wrapper also
reports subsequent inner-frame loads as blocked navigation, even when a CSP
refusal replaces the child document. All report frame
responses use `no-store` and `no-referrer` (#0369).

The report read API separates default metadata (`GET .../sessions/{id}/report`)
from explicit revision source (`GET .../report/revisions/{revision}/source`).
Default metadata includes retained revision summaries;
`GET .../report/revisions/{revision}` returns one revision's metadata without code.
Both use active-session service access.

`ReportView.vue` occupies `/reports/session/:sessionId`. The chat Report button
and stored chat history open it; active-session `report_updated` events open
the requested revision and refresh browser feedback even for the same revision.
Previous/next controls select retained revisions. Review and render details are
behind a Details toggle; source is never rendered as application markup. Mask
changes reload the isolated document with fresh channel configuration. Print
messages travel through the trusted wrapper to the report bridge's native print
function.

HTML downloads verify runtime asset SHA-256 digests against the manifest, inline
the runtime and CSS, and retain an opaque sandboxed `srcdoc` inside a trusted
offline wrapper. The wrapper's meta CSP blocks network connections, navigation,
workers, forms and outside resources. A trusted Print button targets the inner
document. The current mask travels with the download as a display setting; it
does not remove underlying financial values from the source. Browser and
copied-package Electron tests cover the viewer, print relay, download,
navigation blocking and reopening (#0371). The mask is in-memory, so a reopened
window starts unmasked (#0424).

### macOS disk image assembly

`desktop/bundle.js` repairs payload symlinks and copies license files before
Electron Packager seals the app. With a release keychain, Packager signs the
native payload and Electron bundle with Developer ID Application and Hardened
Runtime. The [release workflow](../.github/workflows/macos-release.yml) wraps
the signed app in a signed macOS arm64 DMG with an Applications shortcut. It
tests a copy of the signed app, notarizes the disk image, staples Apple's
ticket, and checks Gatekeeper acceptance before uploading the DMG for release
staging. Signing credentials come from the
`macos-release` Actions environment.

### Windows installer assembly

`desktop/bundle.js` emits `bundle.json` alongside the relocatable directory,
recording platform, architecture and application version. Its optional
`--app-version` argument also sets Electron's packaged application version.
`scripts/build_windows_installer.py` accepts only a manifested Windows x64
bundle with the expected native runtime paths. It verifies the pinned compiler
installer digest, expands the compiler in temporary portable mode, and compiles
`desktop/installer/windows.iss` (#0352). Artifact metadata and a SHA-256 sidecar
accompany the executable.

The per-user installer keeps program versions under
`%LOCALAPPDATA%\Programs\midinero\app-<version>`, apart from the
application data directory. Upgrades repoint the Start Menu shortcut; old program
versions remain until uninstall. The uninstall log owns program files only; no
rule removes the database, settings or other data. Test installers have a
separate AppId and are the only artifacts accepted by the upgrade check, which
runs an install-upgrade-uninstall lifecycle with an isolated
disposable database and the application PATH stripped of developer tools.

The [Windows release workflow](../.github/workflows/windows-release.yml) builds
and checks a versioned Windows x64 bundle and compiles its unsigned installer
with the normal per-user identity. The hosted runner installs that artifact,
exercises a copy of the installed app against disposable data, and verifies
uninstall removes the executable. The [release workflow](../.github/workflows/release.yml)
builds both desktop assets and the checked Linux amd64 container from one
version tag. It uploads all assets to one draft GitHub Release after the three
builds pass. A maintainer publishes the draft.
