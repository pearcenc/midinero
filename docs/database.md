# Database connections & scoping

This document is the authoritative standard for **how the database is reached**:
one file, where it lives, what is set on every connection, how a test gets a
database of its own, and what a test may never open.

## The one rule

> **A test never opens the database somebody uses.**

It is a **path** rule, and it lives in one place,
[`scripts/disposable_db.py`](../scripts/disposable_db.py):

> A database a test may open is a SQLite file whose name ends in `.test.db`, or
> an in-memory one. Anything else is refused before the caller touches it.

It is a rule about the *name*, deliberately, not about the directory. A
directory rule ("under a temp dir") admits a real database somebody moved, and
depends on a `TMPDIR` the caller controls. A name rule cannot be satisfied by
accident: the application's file is `midinero.db`, every documented example is
`midinero.db`, and nothing that matters is called `*.test.db`.

The database-backed suites enforce the rule before touching a file:

| Where | When |
|---|---|
| `scripts/run_tests.py backend` and `e2e` | before migrating or resetting a test file |
| `backend/tests/conftest.py` | at **collection**, on `MIDINERO_DATABASE_URL` — so a stray export cannot be emptied by the autouse cleanup fixtures |

`backend/tests/test_disposable_db.py` pins the rule, including the refusal's
wording: a guard nobody can act on is only half a guard.

**The rule's second half: nor the settings file somebody uses** (#0425).
App-wide settings — the provider, the models, the localhost port and token
setting, the agent's budgets — are not in any database. They live in one JSON
settings file (`app/settings_file.py`, `MIDINERO_SETTINGS_FILE`, by default
`<app dir>/settings.json`), and a test that changes one writes it. In a
checkout that default is the developer's own file, so the same module adds the
matching name rule: a settings file a test may touch ends in `.test.json`.
`conftest.py` gives every test its own `*.test.json` under a temporary
directory and refuses at collection if the configured one breaks the rule; a
session check fails the run if the checkout's `settings.json` appeared during
it. Every runner passes its own disposable settings file and uses
`scripts/disposable_db.py` to check the name.

The `application_settings` row holds `local_timezone` and
`query_financial_data_enabled` because they change what one set of books means
or what may be done with it. Container MCP access has a dedicated table. See
[`architecture.md`](architecture.md#configuration-what-moves-and-what-does-not).

## Where the URLs come from

One variable, `MIDINERO_DATABASE_URL`, read by `backend/app/config.py`. Unset,
it is `midinero.db` in the application directory `app/appdir.py` chooses — beside
a writable checkout, and otherwise the platform's per-user location, because a
bundle has no checkout to sit beside (#0311). Nothing else derives it, nothing
overrides it.

`python -m app.migrate` creates that directory, owner-only, before it opens the
file: on a first run there is nothing there and SQLite does not create a
directory, it fails to open.

| Context | Database |
|---|---|
| `make dev`, `make migrate`, `python -m app.serve` | `MIDINERO_DATABASE_URL`, i.e. the app's own file |
| `make demo-db`, `make desktop-dev-demo` | `$DEMO_DIR/midinero.db` (default `demo/` in the checkout), a new file the generator creates; app state under `$DEMO_DIR/app` |
| Backend test gate | Temporary `suite.test.db` and `settings.test.json` per run. Overrides are `MIDINERO_TEST_DATABASE_FILE` and `MIDINERO_TEST_SETTINGS_FILE`. Each test gets its own settings file. |
| Browser E2E | Temporary `suite.test.db` and `settings.test.json` per run. Overrides are `MIDINERO_E2E_DATABASE_FILE` and `MIDINERO_E2E_SETTINGS_FILE`. |
| the container image | `MIDINERO_DATABASE_URL` from its environment; it has no `.env` and reads none |
| a desktop bundle | `MIDINERO_APP_DIR` from the launcher, so `<app dir>/midinero.db` — or any file the user creates or opens from the File menu, and the last one opened at the next launch (#0426) |

Both runner overrides are subject to *The one rule* above — pointing one at
`midinero.db` is refused, not honoured.
The runner reserves both filenames before resetting either one. It removes the
`.test-run` marker directories during cleanup. If a process was forcibly
killed, remove its markers after confirming the run has stopped.

## The one file

One SQLite database. Deleting the file is how a database is reset; there is
nothing to provision and no server to start.

The container image builds SQLite **3.54.1** rather than use Debian bookworm's
3.40.1, which refuses agent queries on `agent_reporting_recurring_items` that
3.54.1 allows (#0396). The image build asserts the version and FTS5, and
`scripts/check-container.sh` reads every curated relation through the agent's
query path on the built image. Elsewhere SQLite comes with the interpreter and
is not pinned separately: the desktop payload carries the one in its pinned
python-build-standalone CPython (`desktop/runtime.json`), and the backend suite
uses whatever Python runs it.

```sh
# Create or upgrade the app's own database, and serve against it.
make migrate
cd backend && uv run python -m app.serve

# Or point either at another file.
MIDINERO_DATABASE_URL="sqlite+aiosqlite:///$HOME/midinero.db" make migrate
```

Files ending in `.db`, `.sqlite`, or `.sqlite3` and their SQLite sidecars are
gitignored. MS Money files and OFX/QFX exports are also ignored. The OFX/QFX
fixtures under `backend/tests/fixtures/` use fictional financial data.

The local sandbox keeps each chat's files in a folder **beside the
database file**, `<file name without .db>-sandbox/<chat uid>/` — `midinero-sandbox/`
in a checkout or the application directory (#0399). Each folder goes with its
chat; the whole directory goes with the file, so the test runners delete it with each disposable `*.test.db`. `*-sandbox/` is gitignored. A file the user attaches to a chat has a
`chat_uploads` row; its bytes live in that chat's folder under `uploads/`, never
in the database (#0413).

### Saved grid layouts

`grid_layouts` holds each data grid's column arrangement, one row per grid, so
every database file keeps its own (#0437; why per file is in
[architecture](architecture.md#configuration-what-moves-and-what-does-not)).

| Column | Holds |
|---|---|
| `grid_id` | the primary key: an allowlisted grid id (`app/grid_layouts.py::GRID_IDS`) |
| `layout` | JSON `{order, hidden, widths}`: column ids in display order, hidden column ids, widths in whole pixels |
| `updated_at` | when the layout was last replaced |

A grid with no row uses its defaults, and resetting a grid deletes its row.
Every write goes through `app/repositories.py::put_grid_layout`, which refuses
an unknown grid id or anything that is not a layout and clamps widths to
24–2000px; the stored document is at most 8 KiB. It is not a source of any
curated view, so the agent's SQL authorizer refuses it. The e2e `clear-db` endpoint clears it with the other tables.

### One-time Money import record (#0460)

`money_import_record` belongs to the database file, not the app-wide settings.
Its primary key and `CHECK (id = 1)` allow at most one row. The row stores the
uploaded filename (no client path), UTC `imported_at`, and the JSON commit
summary. An atomic repository insert claims it before any financial writes;
its summary and imported data commit in the same transaction. Failure rolls
back the claim too. Independent concurrent sessions cannot both import.
Deleting accounts, schedules or postings does not delete the record.

Revision `0032_one_money_import` detects existing rows whose FITID starts
exactly with `mny:`. It writes one record using the minimum `created_at` of
those ledger rows, with null filename and summary because those historical
facts cannot be reconstructed. A fresh database or one with only QFX history
has no record. Downgrade is refused: discarding the guard would permit a
second import. The table is outside the curated reporting views and its
contents are unavailable to agent SQL.

Backups include the record. Restoring a pre-import backup restores eligibility;
restoring a post-import backup keeps import disabled. The test-support reset
clears the record along with financial rows on its disposable database.

## A synthetic demo database

`make demo-db` generates a fictional household for demos and for trying changes
against realistic synthetic data (#0421).

`backend/app/demo_household.py` builds the household as a **pure function of
`(seed, as_of)`** that returns plain rows; the same inputs give the same rows.
`backend/app/demo_db.py` is the thin writer. The household is two earners over
36 months ending on `as_of` (default today): two checking accounts, savings, two
credit cards with statement cycles, and a HELOC with a draw and lender
snapshots. It has payroll with a raise and a bonus, fixed and seasonal bills as
labelled recurring series (one price increase, one cancellation, skipped and
proposed occurrences), everyday card spending with a December spike and one
trip, linked transfers for card payments and savings sweeps, weekly budget-only
allowances for groceries, dining and fuel, and about 7% of everyday spending
left unlabelled. About 2,700 ledger rows, nearly all from
import batches, a few hand-entered. Chat history and memories are out of scope
for the generator.

Merchants may be real chains, which AGENTS.md § Safety allows. Nothing else is
real: there are no people (accounts are named by purpose, earners by employer),
no addresses, the routing number is `000000000` and every account number starts
`DEMO-`. `tests/test_demo_household.py` checks that over random seeds and dates.

The last week, `(as_of − 7 days, as_of]`, is **held back** from the ledger and
written as a QFX statement under `$DEMO_DIR/statements/` for each account with
activity that week (both cards always have some). The
statements carry the accounts' identifiers, so each import binds to its account.
Most recurring payments in that week were entered by hand, as "Enter in
ledger" would, so on `as_of` only a few bills are past due: the three with a
proposed link awaiting review, and sometimes one the household forgot.
Importing the statements adds the week, offers each hand-entered row a match to its bank
row, and proposes recurring-occurrence links for the rest. `card-a.qfx` also repeats the
last days before the cutoff, which the import reports as skipped duplicates.

**The forecast is tight on purpose.** Each card's statement closed three to
four weeks before `as_of`, and its balance is the one reported at the last
import, so the forecast shows two payments per card: the closed statement and
the cycle since. A dental bill, the homeowners premium and the property tax
fall due within about six weeks. The generator runs the app's own projection
(`app/forecast.py`) over the schedule and sets each checking account's opening
balance so its lowest forecast point over six months is a few hundred dollars
above zero (`projected_lows`).

**The generator creates a file and never opens one that already exists.** An
existing database, `-wal`/`-shm` sidecar or statements directory is a refusal,
not a wipe. It takes an output directory, not a URL, and migrates the new file
to head with `python -m app.migrate` in a subprocess whose environment has every
`MIDINERO_` variable removed, so it cannot be pointed at a database someone uses.
`tests/test_demo_db_integration.py` generates into a temporary `*.test.db`, so a
migration that breaks the generator fails the suite.

## Connect-time pragmas

Four of SQLite's defaults are wrong for this app and all four are set on
**every connection the engine opens**, not once per database
(`app/db.py::apply_connect_pragmas`, applied through `configure_sqlite_engine`
— which the app's engine, `app/migrate.py` and `alembic/env.py` all go through,
so no connection is exempt).

| Pragma | Default | Here | Why |
|---|---|---|---|
| `foreign_keys` | `OFF`, per connection | `ON` | Deleting an account must take its ledger entries with it. With the default the cascade silently does nothing and the ledger keeps rows pointing at an account that is gone. |
| `journal_mode` | `delete` | `WAL` | The default journal blocks readers for the length of a write, and a chat turn writing while the UI reads is the ordinary case. A property of the file, so setting it per connect is idempotent. |
| `busy_timeout` | 0 (5 s via CPython's `sqlite3`) | 5000 ms | Made explicit rather than inherited from a driver default. Long enough for any write this app makes; short enough that a real deadlock surfaces. |
| `synchronous` | `NORMAL` under WAL | `FULL` | `NORMAL` can lose the last transactions on power loss. Acceptable for a cache, not for the only copy of somebody's financial records. One fsync per commit, on a database one person writes to a few times a minute. |

A Unicode-aware `lower` is registered on every connection too. SQLite's built-in
folds ASCII only, and SQLAlchemy compiles `.ilike()` to `lower(a) LIKE lower(b)`
on this dialect — so without it, a ledger search for `ünïcode` would silently
not match `Ünïcode`. That is also why `labels` is indexed on `name` rather than
on `lower(name)`: an index whose stored keys depend on an application-defined
function is wrong for anything that opens the file without that function
registered.

**The payee/memo search has no index.** A leading-wildcard `LIKE` is a scan
with or without one, and at the real ledger size (about 9,300 rows) the search,
including the count and sum over the whole filtered set, takes a few
milliseconds. If the ledger grows by an order of magnitude, SQLite's FTS5 is the
answer, not a trigram index.

## Live change observation (#0480)

`app/live_updates.py` holds one observer connection from the application engine
for the lifetime of the backend. It samples SQLite's `PRAGMA main.data_version`
about every 750 ms and compares values on that same connection. Each sample
ends its transaction. New subscribers can wake the shared observer for a
fresh baseline before their initial reads. The result covers committed writes
from any other connection, including a background job or an import using a
repository directly. Pure reads and rolled-back writes leave the revision unchanged. The
observer establishes a fresh baseline and invalidates clients after connection
loss. A new backend starts a new epoch after a database switch, restart or
restore. Supported switches occur with the old backend stopped. Unexpected
replacement of an open SQLite file ends the observer and requires a restart.

A second snapshot checks app-wide settings file metadata, provider credential
file metadata, the selected Codex profile and local model cache, Codex login
and refresh status, and local sandbox availability. The automatic-backup
directory is scanned only when its metadata changes. The local day also
invalidates time-dependent data such as HELOC staleness, recurring items,
forecast and budget. A failing runtime source retains its last good value while the other sources
continue sampling. The observer publishes coarse counters only and keeps
one current value for all subscribers. The event carries no record data,
identity values, paths, credentials or tool arguments.

## Opening other files, and one backend per file (#0426)

A desktop launch can serve any file. File › New… and File › Open…
let the user pick any path, and the shell starts its backend with
`MIDINERO_DATABASE_URL` naming it. Before it touches a file it did not create,
it asks `python -m app.dbfile check <path>`, which opens the file with SQLite's
`immutable=1` — no lock, no `-wal`/`-shm`, nothing written — and refuses a file
that is not SQLite, has no `alembic_version`, carries a revision this build's
history does not contain, or is locked. A file behind head is then migrated
forward like any other; the upgrade commits once, so a failed one leaves the
file where it was. Menu-opened files are migrated with `MIDINERO_SETTINGS_COPY=0`:
only the launch database may seed the app-wide settings file (#0425). The
recent list lives in the shell's `desktop-state.json`, never in a database.
See [`architecture.md`](architecture.md#choosing-checking-and-switching-database-files-0426).

**The lock file.** SQLite in WAL mode lets two processes open one file, so
`app/dbfile.py` adds the exclusion: every backend takes an exclusive OS lock on
`<file>.lock` beside the database (`fcntl.flock`; `msvcrt.locking` on Windows).
`app.migrate` holds it for its run and the app lifespan from startup until exit,
whatever started the process — the desktop shell, `make dev`, the container, or
a test. The OS releases it when the process dies, so a crash leaves
nothing stale; the `.lock` file itself stays (deleting a lock file someone may
be about to lock would break the exclusion) and is gitignored as `*.db.lock`. A
backend that cannot take the lock within a few seconds exits with *open in
another copy of midinero* instead of serving. `make dev` stops a running dev
backend before it migrates, so its own old process is never the one in the way.

## Backups (#0452)

**One copy function.** Every copy of a database — File › Back Up…, the backup
a restore puts in place, every automatic backup — goes through
`copy_database` in `app/backup.py`, also run as `python -m app.backup <source>
<destination> [--overwrite]`, which prints one JSON verdict line in the shape
`app.dbfile check` uses. It:

1. refuses a destination that is the source or its `-wal`, `-shm`, `-journal`
   or `.lock`;
2. runs the source through `app.dbfile.check_file` — the file check without the
   lock check, because the database being copied is normally open in its own
   backend (or in `app.migrate`, for the pre-upgrade backup) — and refuses with
   its reason;
3. refuses an existing destination unless told to overwrite, a missing folder,
   and a disk with less free space than the source's size;
4. creates a partial file, `<name>.partial-<hex>.db` (`.test.db` for a test
   source), owner-only (mode 600) before anything is written, in the
   destination's folder, and copies into it with SQLite's online backup API in
   a single step (`pages=-1`) from a read-only connection. One step reads one
   snapshot, so a concurrent writer can neither restart it nor tear it;
5. sets the copy to `journal_mode=DELETE`, so it has no sidecars, and verifies
   it: `PRAGMA integrity_check` is `ok`, `PRAGMA foreign_key_check` is empty,
   and `alembic_version` equals the source's;
6. closes it and renames it into place, with `os.link` (no overwrite, atomic)
   or `os.replace` when overwriting.

A copy that fails at any step is deleted and the failure is returned with a
reason; no partial file, `-wal` or `-shm` is left. Reading a WAL-mode source
that nothing has open can leave an empty `-wal` and `-shm` beside it; the copy
removes those afterwards unless a backend holds the source's lock. The file
system's copy is never used: committed data can still be in the `-wal`, and a
backup someone opened may hold data in its own.

**The split check.** `app/dbfile.py` has `check_file` (SQLite, has
`alembic_version`, a revision this build knows) and `inspect`, which adds the
lock check; `python -m app.dbfile check` runs both, as before, and adds the
file's transaction count and newest transaction date to an `ok` line for
Restore from Backup…'s confirmation. A file nothing has open is read with
`immutable=1`. The backup reads its source's revision over an ordinary
`mode=ro` connection instead, which sees the WAL: `immutable=1` ignores it and
can be stale on an open file.

**Automatic backups.** A feature about to make a large change calls
`backup.take_automatic_backup(reason)` (`automatic_backup` off the event
loop) and is told the backup's name, a failure with a reason, or
*unavailable*. The folder is `MIDINERO_BACKUP_DIR`, which the desktop shell
sets to `<app dir>/backups`; without it (`make dev`, the container) every
answer is *unavailable* and the calling feature decides what to tell the user.
No request can choose a destination. Each database has its own subfolder,
`<name>-<first 12 hex digits of the SHA-256 of its resolved path>`, created
owner-only, so two files with one name in different folders never share or
prune each other's backups; a database that moves gets a new subfolder and the
old one is left alone. A backup is named `<name> before <reason>
YYYYMMDD-HHMMSS.db`, with `-2`, `-3`… when a name is taken. `GET /api/backups`
supplies availability and the open database's newest backup name to
Settings › System. The live feed invalidates that status when it changes.

**Retention.** After a new automatic backup is written, all but the five newest
with the same reason in that subfolder are deleted. A file whose lock is held
is skipped, and a file whose name is not an automatic backup's — a manual
backup among them — is never deleted.

**Names keep a test database a test database.** `<name>` is the file name
without `.db`, or without `.test.db` for a test database, whose backup and
partial names then end in `.test.db`. The test runners and
`backend/tests/conftest.py` set `MIDINERO_DISPOSABLE_ONLY=1`, under which
`app.backup` refuses a source or destination not named `*.test.db`
(`scripts/disposable_db.py`'s `require_disposable_file` is the same rule).

Backups are plaintext, owner-only, and hold only the database file: not the
settings file, not chat uploads.

## Chat tool policies and captured attachments

`chat_tool_policies` records a rule for the reviewed tool or MCP service
revision, optional chat scope and enrolled database binding. Built-in tools
use a reserved service identity and a versioned built-in scope. Session scope
uses the chat ID and durable scope uses zero. A
policy change and its `chat_tool_policy_events` row share one SQLite
transaction. The table records structured rule IDs, modes and scopes.
External call audits record the dispatched service ID, original tool name and
registration revision in the approval metadata. Automatic call audits also
include the policy applied at dispatch. A tool call audit records whether it
offered files, and the attachment audit records the service registration and
source tool call ID. Playbook drafts verify the attachment against that call.

The private app-wide settings file holds the installation UUID. The
enrollment binding combines that UUID with the canonical SQLite path and
the filesystem's file ID and device, plus its birth time when available.
A copy to another path, another installation, or an atomic replacement
gets a different binding. The desktop restore operation moves the original
database aside before installing a new verified copy, so a restore at the
same path also loses standing authority. Policy events remain available as
history. The app does not migrate in-process approvals to standing rules.

A captured file uses the ordinary `chat_uploads` row and workspace storage.
The nullable unique receipt binds a grant and candidate to the committed
upload in the initiating chat message. Transfer checks run before fetching
and again before storing, with the final deduplication and attachment write
serialized in one SQLite writer transaction. Capture and resource handles
are process-local and absent from the SQLite record.

## MCP tool context (#0480)

`chat_sessions.mcp` distinguishes MCP audit and report owners from browser
chats. Ordinary chat, upload and report routes exclude these rows. Each MCP
tool audit uses the existing `chat_tool_calls` table and links to its own MCP
session row. Reports use the same revision store, scoped to that owner. The
reporting SQL authorizer keeps both chat and MCP bookkeeping outside its
curated financial views. Downgrading past `0033` requires a backup once an MCP
session owns audit records.

The local MCP sandbox uses `<database stem>-sandbox/mcp-<uuid>/`. Ordinary
chat folders use `<database stem>-sandbox/<uuid>/`. MCP never mounts chat
uploads. Read-only financial SQL and finance writes still use the existing
connection and repository paths. The MCP tool runtime starts an explicit
`BEGIN IMMEDIATE` after confirmation. Its bound service session uses savepoints,
so only the outer commit makes the mutation and successful audit durable. The
recurring enter, skip and ledger update and delete tools also compare the reviewed state
under that write lock.

## Container MCP access (#0481)

`mcp_access` has a primary key and `CHECK (id = 1)` for at most one row.
Revision `0034_mcp_access` creates it empty. Clients need an issued token to
connect. Settings stores an opaque generation UUID and a 32-byte SHA-256 verifier. The bearer itself
never enters the SQLite session. The table is outside the curated reporting
views.

A Settings change compares the generation it read with the current row in the
write statement. Concurrent creation claims the singleton once, and concurrent
rotation replaces only the generation that the Admin reviewed. An approved
MCP financial write checks the same generation after `BEGIN IMMEDIATE`, before
entering the shared service. Rotating first invalidates the approval. A write
that gets the lock first commits before rotation can commit.

SQLite backups carry the verifier. Restoring a backup may restore an older
credential. Regenerate from Settings before
re-exposing a restored server.

## The migration path

`backend/alembic/versions/` starts from **one baseline**, `0001_baseline`,
generated from `Base.metadata` and reviewed, and extends it. Each revision's
docstring states its data rules in full; in brief:

| Revision | Adds or changes |
|---|---|
| `0002` | the curated reporting views (#0304) |
| `0003` | the occurrence-override store (#0318) |
| `0004` | the views that expose it (#0322) |
| `0005`–`0007` | Codex model routes, per-role reasoning effort, hosted-search settings |
| `0008` | nullable JSON `chat_messages.web_citations`: each final answer's structured URL citation spans (#0335) |
| `0009` | rebuilds the newest-import evidence view with nested subqueries so the authorizer recognizes its curated reads; drops `chat_sessions.tagging_workflow` (#0347) |
| `0010`, `0011` | the `codex_home_owned` selection (#0354); the active model source and custom endpoint metadata (#0358). Neither stores a credential: bearer tokens live only in private files under the application directory |
| `0012` | `recurring_items.anchor_day`, recovered from uninterrupted occurrence history where it can be and otherwise the current pointer day; no date is guessed from an isolated February occurrence (#0362) |
| `0013` | nullable budget-category references on ledger entries and recurring items, `ON DELETE SET NULL` (#0365) |
| `0014` | `chat_reports` and `chat_report_revisions` (#0369), described below |
| `0015`, `0016` | `mask_amounts` (#0372) and `help_dismissals` (#0349) on `application_settings` |
| `0017_single_labels` | one nullable `label_id` per ledger entry and series, `tags` renamed to `labels`: an explicit budget category wins, else the lowest attached tag id, else null. Downgrade is refused, because discarded associations cannot be reconstructed |
| `0018_budget_only` | a default-false `budget_only` bill flag, refused on deposits, and the `dismissed` occurrence status |
| `0019_recurring_transfers` | nullable `recurring_items.to_account_id`: a distinct destination, bill kind and `budget_only=0`; destination deletion does not cascade |
| `0020_transfer_without_payee` | the schedule's payee nullable for transfers; ordinary bills and deposits keep one, and no synthetic payee is inserted |
| `0021` | `desktop_token_required` and `desktop_port` (#0389) |
| `0022`–`0024` | `sandbox_backend`, defaulting to `pyodide`; any value but `pyodide` or `pyvisor` becomes `pyodide`, because the sandbox cannot be off (#0398, #0419) |
| `0025` | `chat_uploads` (#0413) |
| `0026` | nullable `sha256`, `first_date` and `last_date` on `imports`, recorded by each QFX import so a later preview can warn about a repeat (#0417) |
| `0027` | drops `mask_amounts`: the amount mask is in-memory UI state (#0424) |
| `0028_app_wide_settings_file` | drops every app-wide column, leaving `id`, `local_timezone`, `query_financial_data_enabled` and `updated_at` (#0425) |
| `0029` | `grid_layouts` (#0437) |
| `0030` | the partial unique index `uq_link_occurrence_proposed`, at most one `proposed` link per occurrence: each keeps the latest `manual` proposal or else the earliest, and the others become `superseded`, so Unmatch can still offer them again (#0440) |
| `0031_remove_amazon_import` | drops the six `amazon_*` and four `purchase_classification_*` tables with their rows, and the saved layouts of the Amazon grids; labels already applied stay on their ledger entries. Downgrade is refused, because the rows cannot be reconstructed |
| `0032_one_money_import` | singleton import record and backfill from `mny:` ledger FITIDs; records unknown historical filenames/summaries explicitly, and refuses downgrade |
| `0033_mcp_tool_context` | identifies MCP audit and report owners in `chat_sessions`; existing sessions remain browser chats |
| `0034_mcp_access` | creates the container MCP access singleton table without a credential |
| `0035` | database-bound chat tool policies and their change history (#0486) |
| `0036` | nullable captured-attachment receipt on `chat_uploads` (#0482) |
| `0037` | playbook identities, revisions, reviewed drafts and their active FTS5 index (#0485) |

Before `0028` runs, `app.migrate` creates a missing settings file and, unless
`MIDINERO_SETTINGS_COPY=0`, copies the app-wide columns of the database it is
migrating into it, validated, with defaults for the rest; a failed copy exits
before the migration, so the database is unchanged. Once the file exists, those
columns of any database migrated later are dropped unread.

The effective-date/count reporting functions use pure scheduling rules and the
configured local date. The authorizer allowlists these scalars; they perform no
I/O and do not widen access to tables. Forecast materialization uses the same
service normalization. Startup and the sixty-second lifecycle task persist
elapsed dismissal history through services/repositories; read-safe API and SQL
requests remain read-only before or after catch-up. Dismissal records effective
amounts and finite counts without payments or balance changes.

- `python -m app.migrate` (`make migrate`) brings a file to head. One process
  owns one file (the lock file, above), and SQLite serializes writers anyway.
- **A file behind head is backed up before it is upgraded (#0458).** With the
  lock held, `app.migrate` reads the file's revision and, when it is behind
  head and `MIDINERO_BACKUP_DIR` is set, takes an automatic backup with reason
  `upgrade` (*Backups*, above). A failed backup stops the run with its reason
  and the file is not migrated. A new file, or one at head, takes none; without
  a backup folder the upgrade goes ahead and logs that no backup was taken;
  `MIDINERO_UPGRADE_BACKUP=0` skips the step, which the desktop shell sets for
  the migration after a restore. The pre-upgrade backup is for going back to
  the previous build: restored into this build, it is migrated forward again.
- `app/schema_version.py` refuses to serve a database that is **behind or
  ahead of** head, which is what makes "the code and the schema arrived
  together" checkable. It catches `DatabaseError`, because "no such table" is
  an `OperationalError` here.
- `alembic/env.py` sets `render_as_batch`, because SQLite cannot `ALTER COLUMN`
  and Alembic's batch mode recreates the table instead. **Batch mode recreates
  from the reflected definition and silently drops what the reflection did not
  carry**, which is why `tests/test_migrations.py` compares the migrated schema
  back against `Base.metadata` on every run rather than trusting the revision.
  SQLAlchemy does not reflect inline foreign-key delete actions, so the schema
  test validates those against `PRAGMA foreign_key_list` before normalizing that
  known difference.
- `tests/conftest.py::delete_tables` orders a cleanup's deletes by the schema's
  own dependency graph, because foreign keys are enforced.
- **A revision that changes data and DDL together runs under a savepoint**, so a
  failure rolls both back (`0017`, `0018`, `0020`). `0020`'s batch rebuild
  disables foreign-key enforcement only on the migration connection, inside an
  Alembic autocommit boundary, then validates foreign keys and restores
  enforcement.
- **A revision that recreates views must not reference a column a later
  revision adds.** The latest view-refreshing revisions take their definitions
  from `app/reporting.py`; earlier ones use the frozen DDL in
  `app/reporting_legacy.py`, so a fresh upgrade replays the whole chain. When a
  view changes, freeze the definition the earlier revisions expect.
- **A table rebuild has two SQLite traps, and `0003` is the worked example.**
  The rebuild ends in `ALTER TABLE … RENAME`, which re-parses every view and
  fails on one naming a table that does not exist yet — so a revision that
  rebuilds a table drops the curated views first and recreates them last. And
  dropping a table that other rows reference trips the foreign key:
  `foreign_keys = OFF` is a no-op inside the migration's transaction, and
  `defer_foreign_keys` leaves a violation the renamed table never repays, so
  `0003` moves the referencing rows into a temp table for the rebuild and puts
  them back. `tests/test_migrations.py` migrates a file holding such a link from
  `0002` and checks it survives.
- **A revision that changes data is tested on data.** `0003` carries a pending
  occurrence's amount that differs from its series into the override store
  before nulling the column; the test seeds that case at `0002` and asserts it
  after the upgrade, and its downgrade writes the amounts back. `0020`'s
  populated migration test checks every dependent row and financial entry.

**The single baseline has an expiry.** The moment this app is on somebody
else's machine, their file is data that cannot be regenerated, inspected, or
dropped and rebuilt, and every revision after that is forward-only against a
file nobody will ever see. That inversion is a v1.0 gate (`docs/architecture.md`
§ *Pre-1.0: no backwards compatibility guarantee*), and a rewritable baseline is
defensible only before it.

## The memory search index

Agent memory tools are disabled (#0346); the retained `search_memories`
implementation uses SQLite **FTS5** full-text search (#0327). The baseline
creates `memories_fts`, an *external-content* FTS5 table over
`memories.content` (`content='memories'`, `content_rowid='id'`,
`tokenize='porter unicode61'`), so it stores the index but not a second copy of
the text, and English word endings are stemmed away (`payments` finds `Pays`).

- **Triggers keep it in step, not the repository.** `memories_fts_after_insert`,
  `_after_delete` and `_after_update` (on `content` only) write the index from
  inside SQLite, so every write path is covered: the ORM, a raw `DELETE`, a
  cleanup. A test writes through raw SQL and runs FTS5's
  `integrity-check` to prove it.
- **It is migration-only DDL.** Neither the virtual table nor its shadow tables
  (`memories_fts_data`, `_idx`, `_docsize`, `_config`) are in `Base.metadata`.
  `app/models.py::is_memory_fts_table` names them, and `alembic/env.py` and
  `tests/test_migrations.py` use it to leave them out of the schema comparison.
  A `Base.metadata.create_all` database has no index; tests that search memories
  run against the migrated file.
- **A revision that rebuilds `memories` must recreate the triggers.** Batch mode
  drops the old table, and its triggers go with it; nothing reflected brings
  them back. Keep `memories.id` stable across the rebuild, or rebuild the index
  with `INSERT INTO memories_fts(memories_fts) VALUES ('rebuild')`.
- **Ranking and query handling.** `repo.search_memories` orders by `bm25()` then
  `id`. The agent's query never reaches `MATCH` as written:
  `app/memory.py::memory_match_expression` cuts it into the alphanumeric tokens
  the tokenizer indexes and quotes each one, joined with `OR`. FTS5 syntax
  (quotes, `NEAR`, `*`, `column:`) in the query is just text. A query with no
  tokens returns no hits.
- **The agent's SQL cannot read it.** `memories_fts` is not a curated relation,
  so the reporting authorizer refuses it like `memories` itself.
- **FTS5 must be compiled in.** It is in the development interpreter's SQLite
  and in the payload's standalone CPython. `scripts/check_payload.py` checks
  the payload's SQLite, and a missing FTS5 also fails the baseline migration.

### Procedural playbook search (#0485)

`playbooks` stores the active revision pointer, archive status and optional
verification provenance. `playbook_revisions` stores immutable content by
playbook ID and revision. Source chats use a nullable foreign key with
`ON DELETE SET NULL`. Publication checks the expected revision and archive
state in the same writer transaction. Archiving removes the indexed
document. Republishing creates a new revision and indexes its approved
content. The active-only `playbooks_fts` index ranks title, aliases, scope
and procedure text, and is independent of the legacy `memories_fts` index.

Drafts have a source chat and turn, an optimistic base revision, safe
evidence status and a review version with an expiry. An acceptance token is
bound to the file used for review. The draft never enters the active index.
Playbook tables, draft evidence and policy data are absent from the curated
reporting views.

## The HELOC account kind and lender snapshots

The `account_kind` enum includes `heloc`; `accounts.credit_limit` and
`accounts.interest_rate` are nullable, non-negative terms; and `heloc_snapshots`
holds one dated row of lender-reported figures per submission, cascading from
its account. Availability and utilization are **derivations** (`app/heloc.py`),
so no column stores them, and no snapshot column duplicates the ledger balance.

`agent_reporting_accounts` carries the HELOC terms and the same derivations in
SQL, reconciled with `app/heloc.py` by a test, and
`agent_reporting_heloc_snapshots` exposes the snapshots. The `heloc_snapshots`
table itself is a view source, unreadable by the agent like every base table.

## The agent's reporting surface

The agent gets one bounded read-only SQL statement against a curated surface
(#0114). Three layers bound it, and the thing to check is that all three are
still there:

| Layer | Where | What it stops |
|---|---|---|
| **Curated views** | `app/reporting.py`, created by `0002_agent_reporting_views` and recreated by any revision that changes one | The model sees derived relations, never a table. Names are prefixed `agent_reporting_` because a view called `accounts` would collide with the table it derives from. |
| **An authorizer** | `app/reporting.py::authorize`, installed per query | It fires per action *and per table*, and SQLite tells it which view a read is on behalf of — so `ledger_entries` read **through** a curated view is allowed and the same read written by the model is refused. The allowlist enumerates what is reachable, so a table added later is refused by default. |
| **A read-only connection** | `app/sql_query.py::_open_reader` | `mode=ro` on the file handle plus `PRAGMA query_only`. A write is impossible at the connection even if the other two were wrong. |

None substitutes for another. `query_only` alone leaves every table in the file
readable.

**The override store is reached only through views (#0322).**
`recurring_occurrence_overrides` is a view source — the effective amount in
`agent_reporting_recurring_items` and `agent_reporting_recurring_occurrences`
reads it, and `agent_reporting_recurring_amount_overrides` exposes it with signed
`_cents` amounts beside the series — but a direct read of the table is refused
by the validator and the authorizer like any other base table
(`test_the_agent_reads_the_override_views_through_the_authorizer`).

### What a reader should check to be convinced it is still curated

Not this prose — `backend/tests/test_reporting.py`:

- every table in `Base.metadata` is refused, by column read, by row count, and
  through a CTE;
- the *sensitive* tables are named explicitly (`chat_messages`,
  `chat_tool_calls`, `memories`, `account_identifiers`) and refused every way;
- the source-table allowlist is **derived from the views**, by running each one
  under a recording authorizer, so it cannot drift from them;
- and `tests/test_integration.py` asserts the view columns and the tool's
  docstring are the same list the model sees.

LIKE and GLOB predicates use SQLite functions under the hood, so both pure
matching functions are included in the same scalar-function allowlist (#0339).
`CURRENT_TIMESTAMP` is also allowed because SQLite invokes it while reading
the latest-import evidence view. None of these functions grants access to an
additional table or column.

### Two things the authorizer cannot decide alone

Both are consequences of how SQLite reports a read.

**View flattening.** The planner folds a view into the statement selecting from
it, and the resulting "does this table have any rows" read — a read with an
*empty column name* — arrives with no view attribution. Without allowing it,
`SELECT count(*) FROM agent_reporting_accounts` would be refused. So a
no-column read of a table in `VIEW_SOURCE_TABLES` is allowed. What that can
expose is **a row count of a table the curated views already publish every row
of**, and nothing else: a column read still needs attribution, and no table
outside that set is ever allowed.

**CTE names.** SQLite reports a CTE's name in the same argument as a view's, so
a CTE named exactly like a curated relation would look, inside the callback,
like that relation reading its own source. `validate_financial_sql` refuses such
a name. It is the one place the two layers are not independent.

### The contract the model is given

Three properties of the surface are visible to the model, and
`app/agent_tools.py`'s `query_financial_data` docstring is the single statement
of them:

- **Relation names are unqualified and prefixed:** `agent_reporting_accounts`.
  Attaching the file under an `agent_reporting` alias does not work: the alias
  names the whole database, so every curated name would collide with its source
  table.
- **Money is exact integer minor units, in `_cents` columns**, with
  `money(cents)` for presentation. Integers stay exact through `sum`, `-` and
  comparison with no decimal type at all, and the unit is in every column name
  so it cannot be read as dollars.
- **`agent_reporting_forecast` is a relation, not a function.** SQLite has
  no SQL-language functions and CPython's `sqlite3` cannot register a
  table-valued one. The relation is materialized per query from
  `app/forecast_service.py::build_forecast` — the same function `read_forecast`
  calls — over a fixed horizon (3,660 days forward, a year back), and the model
  filters `projection_date` inside it. The forecast therefore has one
  implementation, not a SQL twin.

The `entry_ids` list is a **JSON array string**, since SQLite has no array
type. Ledger and recurring views expose nullable `label_id` and `label_name`
scalars. The catalog is `agent_reporting_labels`. Text orders by *byte*, so
`ORDER BY payee` puts capitalised names first.

### The agent's connection

> **The agent opens the application's own database URL, read-only. There is
> nothing to point anywhere else.**

The agent's SQL may reach only the database the application is serving (#0218),
and with one file that holds by construction: no setting names a second
database.

An unavailable surface is **reported, not silent**: when the
`query_financial_data_enabled` toggle is on, `lifespan` logs one warning at boot
naming what was missing (never a path), and the System tab (#0202) shows the
curated relation count and the tool's availability.

### The bounds

One statement, 12,000 SQL characters, 1,000 rows, 40 columns, 20,000 bytes per
cell, 250,000 response bytes, and the 200-row / 50,000-byte recommended budget
above which rows are withheld without an explicit `LIMIT`. Three more:

| Bound | Mechanism |
|---|---|
| statement timeout (15 s) | a progress handler that aborts at a deadline |
| lock timeout (1 s) | `PRAGMA busy_timeout` |
| concurrency (2) | a semaphore, over worker threads |

The `/health` `agent_sql` block reports attempts, active, completions,
rejections, timeouts and errors. `pool_initialized` is always false: there is no
pool, because a connection is opened per query and closed with it. The exact
model-authored statement is retained in the server-side tool audit, and a
failure reaching the model is sanitized — no path, no schema, no driver detail.

Overdue pending bills and deposits project on the application's local today
(#0385), one row per occurrence, oldest first before today's on-time rows.
`due_date` retains the original occurrence identity for display and actions;
`projection_date` controls span inclusion, daily balance effects, chart/grid
navigation and hiding. Days before today remain at the balance-as-of-today
anchor. A span excluding today excludes overdue projections. Budget Only
schedules still dismiss elapsed occurrences and never become overdue.
The API, `read_forecast` export and materialized `agent_reporting_forecast`
relation share this derivation. Filter the relation by `projection_date` for a
forecast window; daily-balance rows carry that day's date in both date columns.

### The reporting surface's date basis

**The reporting surface does not use the database's idea of today.** SQLite's
`date('now')` is UTC, while the application computes the same facts from its
configured `local_timezone` (default `America/New_York`). Between the local
midnight and UTC's the two disagree, so a view using it would report
`overdue_days` a day off from the Bills grid and start the forecast's horizon a
day early (#0190).

**The zone is a stored setting, not an environment variable** (#0199). It
lives on the `application_settings` singleton row — one of the two settings that
stay with the file, because a business's books may run on another zone (#0425)
— and is changed from the Settings page; a `MIDINERO_LOCAL_TIMEZONE` still set
in the environment is logged as ignored, not obeyed. See
[`architecture.md`](architecture.md#configuration-what-moves-and-what-does-not).

The basis is named once and reaches both halves:

| Half | Where |
|---|---|
| Python | `app/clock.py` — `clock.today()`, reading the per-request settings snapshot; no module under `app/` calls `date.today()`, and a test enforces it |
| SQL | `local_today()` — registered on **every** connection by `app/reporting.py::register_functions`, which calls `clock.today` itself |

`local_today()` is a per-connection Python function, so it needs no access to
the settings row, and it is a *callable* rather than a value so a long-lived
connection still answers with today's date tomorrow.

Every curated view that mentions a date calls it —
`agent_reporting_recurring_items` for `overdue_days` and `liveness` — so **every
reader gets the app's date**, and a test asserts the view's own SQL contains
`local_today()` and neither `date('now')` nor `CURRENT_DATE`.

Changing the zone needs **no migration and no DDL**: it is one `UPDATE` on the
settings row, and both halves follow it on the next use. `app/db.py` registers
the function on every connection it opens, so there is no pool to re-point, and
`refresh_session_timezone` is a no-op. An integration test proves the two bases
agree **for a zone whose local date differs from UTC's at the moment of the
test**, which is the condition that matters rather than a matching string.

### Runtime logs — where "check the logs" lives

When the operator says **"check the logs"** they mean the running app's
stdout/stderr, **not** the chat data in the database. `make dev`
(`scripts/dev.sh`) writes its files to:

```
/tmp/midinero-dev/
├── backend.log     # uvicorn backend stdout/stderr (:8000)
├── frontend.log    # vite frontend stdout/stderr (:5173)
├── backend.pid
└── frontend.pid
```

- The directory is `PID_DIR="${MIDINERO_PID_DIR:-/tmp/midinero-dev}"`, so it is
  stable and overridable. The browser E2E runner keeps backend and Vite logs
  in its run directory and prints startup diagnostics before cleanup if a server fails.
- `tail -n 200 /tmp/midinero-dev/backend.log`.

## Decision points

Which database am I about to touch?

```
make dev / make migrate / app.serve  -> MIDINERO_DATABASE_URL (default: <app dir>/midinero.db)
                                        + MIDINERO_SETTINGS_FILE (default: <app dir>/settings.json)
backend test gate / browser E2E       -> suite.test.db (in a fresh temporary directory)
the container image                  -> MIDINERO_DATABASE_URL from its environment
Never: a test path opening anything not named `*.test.db`, or writing a settings file not named `*.test.json`. Both are refused, not warned about.
```

![Database topology — the file, the engine, and the two disposable test files](assets/database-topology.svg)

> Source: [`assets/database-topology.d2`](assets/database-topology.d2) ·
> Render: [`assets/database-topology.svg`](assets/database-topology.svg)

![Which database am I about to touch?](assets/db-selection-flow.svg)

> Source: [`assets/db-selection-flow.d2`](assets/db-selection-flow.d2) ·
> Render: [`assets/db-selection-flow.svg`](assets/db-selection-flow.svg)

### Why tests reset their database and never yours

A test suite needs a deterministic starting point, so every test path creates
its database from scratch and deletes it afterwards. That is only safe because
it cannot be pointed at yours: the file it creates has to be named `*.test.db`
(*The one rule*), and `midinero.db` never is.

## Reset semantics

| What | How | When |
|---|---|---|
| A test database | `rm` the file (and its `-wal`/`-shm`) | at the start of every `make backend-test` / `make e2e`, and again at the end |
| A table, inside a run | `tests/conftest.py::delete_tables` | the autouse cleanup fixtures, in foreign-key dependency order |
| The e2e database, between specs | `POST /test-support/clear-db`, which also returns a `*.test.json` settings file to its defaults (#0425) | each spec's `beforeEach` |
| Your own database | delete `midinero.db` yourself, deliberately | never automatically, by anything |

Nothing in this repository wipes a database it was not asked to, and nothing
offers a one-command wipe of a real one: a mistyped target would destroy
financial data. The desktop app's backups (*Backups*, above) are the way back
from a bad change; a test path never backs up or restores anything but a
`*.test.db`.

## Provisioning: Docker is optional

There is nothing to provision: no server to install, no container to start, no
role to create and no extension to enable. `make migrate` creates the file and
the Alembic chain brings it to head.

Docker is needed for exactly one thing, and it is not a database: `make image`
builds the web-server container.

## CI

The CI definition at `.github/workflows/ci.yml` uses no
service containers. Each database-backed job creates its own disposable file.

- **Backend** — lint, format, mypy, the sandbox tests, then
  `make backend-test`, which creates its own disposable SQLite file.
- **e2e** — installs Chromium and runs `make e2e`. The runner creates its own
  file and starts a backend in `MIDINERO_TEST_MODE=1` and Vite on ephemeral
  loopback ports before running Playwright.
- **Desktop bundles** (macOS, Windows) — the Electron suites and copied-bundle
  checks give the backend a `*.test.db` in a temporary application directory.
- **Container** — `scripts/check-container.sh` runs the built image against
  `/data/container.test.db`.

## Anti-patterns

- ❌ Running a test against a database that is not named `*.test.db`, or with a
  settings file not named `*.test.json`. Both are refused by
  `scripts/disposable_db.py`, and the refusal is the point — do not add an
  escape hatch to it.
- ❌ Loosening *The one rule* to "under a temp directory". A real database
  somebody moved would satisfy it, and `TMPDIR` is caller-controlled.
- ❌ Resolving a database location anywhere but `MIDINERO_DATABASE_URL`. Two
  resolvers can disagree. `app/appdir.py` supplies that variable's *default*
  and nothing else; it is not a second resolver, and code that wants the path
  asks `app/config.py`.
- ❌ Opening a connection that bypasses `app/db.py::configure_sqlite_engine`.
  It would have foreign keys off, and the cascade that quietly does nothing is
  the failure this document exists to prevent.
- ❌ Committing a `.db` file. It is somebody's financial records; `.gitignore`
  covers `*.db` and its WAL sidecars, and that is not an invitation to force-add
  one.
- ❌ Introducing a second database of any kind without writing down here what
  keeps a test out of it.

## Report revisions

`chat_reports` and `chat_report_revisions` are session-owned.
Deleting a session cascades to its report and revisions; deleting a turn clears
its optional revision attribution. Archived sessions cannot expose or revise
reports through the repository's session-scoped accessors. Report content is
absent from the curated reporting views.

Revision numbering uses an atomic conditional `UPDATE ... RETURNING`, with an
initial SQLite `INSERT ... ON CONFLICT DO NOTHING`; it does not rely on row
locks. The accepted revision and pruning to the newest 50 documents belong to
the same transaction. Database checks bound content to 1,000,000 UTF-8 bytes,
validate its recorded byte count, and limit titles to 200 characters (#0369).

Report revision claims also require an attributed turn to remain active in the
same conditional SQL statement (#0370); SQLite row locks are not assumed.
Bounded browser feedback updates only render metadata for the requested active
session/revision. The service commits observations before waking tool waiters,
so late feedback survives a wait timeout and process restart.
