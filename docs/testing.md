# Testing

This document is the authoritative testing standard for the `midinero`
repository: what we test, how, and to what threshold. It is enforced by
[`scripts/run_tests.py`](../scripts/run_tests.py), the vitest
frontend harness, local test runners, and GitHub Actions. Run the local gates
before pushing.

The [native test command](../README.md#develop-and-test-on-macos-arm64-or-windows-x64)
runs the same Deno, backend coverage, frontend unit, browser and checkout
Electron suites on macOS arm64 and Windows x64. The individual suite selectors
forward arguments to the underlying test tools. The coverage gate still applies
when using the `backend` selector with pytest filters.

macOS CI runs the shared command and checks the standalone payload and copied
bundle. Windows CI runs the same suites in parallel jobs. One runs sandbox and
backend coverage, one runs frontend unit, browser and Electron checkout tests,
and one checks the payload, copied bundle and isolated installer lifecycle.
Checkout runs report packaged-only tests as skipped. Linux x64 runs the backend,
frontend, browser, container and desktop-source static checks. Platform jobs
use disposable databases, settings and application directories.

The backend job allows 45 minutes and the coverage command records the 20
slowest test durations, with thread stacks after 120 seconds in one test
(#0372). Browser report-view scenarios stub chat-history metadata and message
reads, whose API requires a configured model; report persistence and browser
render feedback still use the disposable backend. The second Electron launch
uses the same `--no-sandbox` setting as Playwright's default launch and reports
the child error, signal and output on failure. This flag belongs only to the
test invocation, not the application launcher.

The container CI job runs `bash scripts/check-container.sh <image>` against the
production image after the application gates pass. It checks production imports
and the bundled CLI, then boots the real entrypoint with `/data` on tmpfs and
`/data/container.test.db`. Health and SPA checks exercise migration and startup
without opening a user's database or publishing a host port; the container and
its temporary filesystem are removed on exit. It also reads every curated
reporting relation through `app.sql_query`, authorizer included, on the image's
own SQLite. The backend suite runs on the test runner's SQLite, so this is the
only check that catches a relation the image's SQLite version refuses (#0396).

Desktop localhost access (#0389) is covered by `test_desktop_auth.py` (all HTTP
paths, invalid/duplicate/missing tokens, live opt-out, fail-closed startup and
the readiness challenge),
the settings integration and migration suites (defaults, persistence, bounds and
ReadOnly refusal), and Electron's `localhost.spec.ts` / `shell.spec.ts` (header
scoping, external redirects, report isolation, token opt-out and fixed-port
relaunch). `readiness.spec.ts` puts a recording stand-in on the backend's port,
proves readiness rejects it without sending the token, then starts the real
backend there and checks that nothing the stand-in saw authenticates (#0442). Desktop test API setup uses `local-api.ts` to issue requests through
the authenticated page; independent clients remain unauthenticated so tests can
prove rejection. All database-backed checks use disposable `*.test.db` files.
The localhost scenario also opens an untrusted browser window while tokenless
access is allowed and verifies both desktop controls are disabled. Backend tests
verify that spoofing an Electron user-agent cannot enable these controls or
write their preferences directly.

## Doctrine: derivations are pure functions, unit-tested

The single most important testing principle in this repo: **derivations are
pure functions of their inputs and are unit-tested aggressively.** `app/money.py`
is the model — every branch is covered by unit and property tests. Every
derivation module (the `DERIVATIONS` list in
[`scripts/run_tests.py`](../scripts/run_tests.py)) has the same
shape: take inputs, return values, no I/O, and be tested to **100% coverage**.

Because derivations are pure, they are tested **without** a database, network,
or mocks of the outside world — the test and the function share only a
deterministic input/output contract.

## Property testing

Calculations are verified with **hypothesis** property tests, not just a handful
of hand-picked cases. `tests/test_money.py` uses hypothesis to assert, for
example, that:

- `round_money` always lands on cents and never moves a value by more than half
  a cent;
- `to_decimal` converts floats through their string form so there is no binary
  noise (i.e. `to_decimal(f) == Decimal(str(f))`) for every finite float in
  range.

Property tests catch the edge cases a human would not enumerate; concrete
unit tests (in the same file) pin the documented behaviour. Both are required
for calculation modules.

## Integration tests

Integration tests exercise the app against a **real database**: a **SQLite
file** the run creates and throws away. The pattern:

- Mark the suite with `pytest.mark.integration`.
- Use the same SQLAlchemy async engine the app uses, so the connect-time pragmas
  in `app/db.py` apply — a suite that opened its own connection would be testing
  a database with foreign keys off.
- Guard it with `skipif(not MIDINERO_DATABASE_URL)`, as the existing modules do.

```sh
cd backend && uv run python -m pytest        # the whole suite
make backend-test                            # the same, with the coverage gates
```

**There is no separate category to run.** When `MIDINERO_DATABASE_URL` is unset,
`tests/conftest.py` creates a disposable one and migrates it, so a bare
`pytest` — or one module, or one test — runs everything.
`scripts/run_tests.py backend` sets the variable itself and adds the coverage
gates; the `integration` marker only says which tests touch a database.

### The local Python sandbox (#0397)

The sandbox is tested at three layers, each against the real thing where it
matters:

- **The harness and the Deno boundary** — `make sandbox-test` runs
  `sandbox/tests/harness_test.mjs` under `deno test` with **exactly the host's
  permission flags**, so a boundary test fails for the reason production would:
  inline code and scripts, separate and capped streams, exit codes and
  tracebacks, timeouts with partial output, a stuck interpreter restarted, the
  no-shell message, globals not leaking, changed files returned, exact
  `decimal`, numpy/pandas offline — and `fetch` (external and loopback),
  WebSocket, Python sockets and `urllib`, host reads and writes, environment
  reads and process spawning all refused. CI runs it on Linux.
- **The backend** — `tests/test_sandbox_backend.py` (DB-free) pins the build
  shape per backend (every build registers the sandbox, and any value but
  `pyvisor` builds as `pyodide`, #0419), availability and the effective
  backend (never off), and the
  local folder sandbox against a fake host: path escapes, symlinks, published
  inputs, discarded `inputs/` changes, the workspace cap.
  `tests/test_sandbox_local_integration.py` spawns the **real** Deno host with
  the backend's own command (skipped without `make sandbox-fetch`; CI fetches
  first) and ends with an end-to-end case: a chat turn through the API,
  on a scripted model, publishes forecast rows, sums them with `decimal` in
  `run_python`, answers from the aggregate, and loses its folder when the chat
  is deleted. A second chat turn asks the agent to smoke-test every shipped
  package; its `run_python` call exercises numpy, pandas, python-dateutil, pytz
  and six, and the reported versions must equal `sandbox/manifest.json`'s, so a
  new or bumped package without a passing smoke check fails the test.
- **The Electron host** — `desktop/e2e/sandbox.spec.ts` drives jobs over the
  real channel (backend → shell → hidden renderer → worker) through the
  test-mode `/test-support/sandbox-run` endpoint. Probes inside the worker show
  `fetch` (external, loopback, the backend's own API), WebSocket, EventSource,
  `importScripts`, WebRTC, `window.open` and `eval` all fail; page-level checks
  show no network, no window, no navigation and no WebRTC candidates; the app
  window sees no harness. Killing the renderer mid-job fails that job and the
  next works, and closing the app window still quits. `scripts/run-desktop-tests.mjs`
  fetches the verified Pyodide files first, since the shell offers no channel
  without them. It runs on macOS and Windows; set `MIDINERO_BUNDLE` to run it
  against a packaged app. `backend/tests/test_sandbox_channel.py` stands in for
  the shell on the backend's end: a job and a 4 MiB message cross, the shell
  dying mid-job fails that job, and a claimed channel is not inheritable. On
  Windows it uses a real overlapped pipe, pinning the handle path, and checks
  that a selector loop is refused. `scripts/check-container.sh` probes the Deno
  host inside the read-only image.

A cleanup fixture empties tables through `tests/conftest.py::delete_tables`,
which orders the deletes by the schema's own dependency graph — foreign keys are
enforced, so a fixture that deletes a parent before its children fails, and
that failure is the pragma working rather than a fixture to route around.

`tests/test_codex_login.py` uses a fake CLI and isolated application directory
to test device-code parsing, single-flight starts, expiry, cancellation,
shutdown, failed commands, status, and the owned-home API gate (#0355). The
fixture emits synthetic codes only; no real Codex profile or credential is
opened. `tests/test_build_payload.py` checks the platform-specific CLI pins
and checksum rejection without downloading a release in the test suite.
`tests/test_codex_refresh.py` uses a fake clock, fake CLI and disposable owned
home to verify the lead window, retries, file lock, atomic replacement, mode
boundary and loop lifecycle. No real token is required.
`tests/test_model_sources.py` and `tests/test_custom_model_routing.py` use fake
tokens, disposable application directories and an in-process model HTTP
transport to check the SQLite/file split, Admin gate, URL validation,
source-specific routing, model catalog, search availability and diagnostics.
The optional live endpoint smoke check uses synthetic content only and is not
part of the routine test suite.

`tests/test_integration.py` hits `/health` and asserts `{"status": "ok",
"db_ok": true}` — the executable statement that migrations and the database are
wired correctly. `tests/test_migrations.py` migrates a fresh file and compares
the result against `Base.metadata`, which keeps the migration chain and the
models in agreement. The `0009` upgrade test drops `tagging_workflow` from
populated chat sessions while preserving the session and message rows.
General batch-label integration coverage approves only one of two transaction
rows and verifies that its add/remove replacement stays atomic, its final tag
membership is checked, and the unselected transaction is untouched (#0347).

Recurring regressions (#0362, #0363) compare forecast dates with the stored
occurrence chain and effective override amounts through month-end skips and
entries. Finite skip cases cover one and several occurrences, multiple overdue
rows, no-op skips, exhaustion and mixed entered/skipped history. Migration
`0012` is exercised with drifted and ambiguous persisted date chains.

Provider-interruption regressions (#0341) inject transport failures into the
agent's stream. They check bounded recovery without another
model call, exact read/write evidence, rejection of unfinished prose, terminal
cancellation/configuration paths, and persisted SSE/history failure metadata.
The chat-store test checks answer replacement and the interruption notice after
reload. All use synthetic data and fake providers.

Migration `0013` is tested on populated records with its category default and
SQLite foreign-key actions. Label tests cover the single-label contract: one
assignment, replacement/clearing, deletion/usage rules, transfer exclusion,
Enter inheritance, re-import and reconciliation precedence, and agent
approval/denial. `0017` tests preserve financial history while collapsing
category/tag conflicts deterministically. Agent fixtures clean before and after
each case so no state leaks between cases.

Budget derivation coverage (#0366) includes unit/property tests of twelve-month
windows, leap years, month-end overrides, finite/one-time/overdue exceptions,
refund direction, transfer exclusion and deterministic cent allocation.
`app/budget.py` is in the 100% derivation gate. Disposable SQLite API tests
reconcile multi-tagged bank and credit entries once, preserve stored schedules,
and exclude card payoff transfers and future register rows from the plan.
An agent test compares `read_budget` with the API response without approval or
sandbox access; route/build tests enforce its read-only availability.

Budget Only lifecycle coverage (#0380) includes pure/property tests of strict
local-day advancement, month-end anchors and finite counts; the recurring module
has 100% line and branch coverage. Populated migration tests compare existing
rows and resolved payment links through the upgrade and verify storage rejection
of Budget Only deposits. Disposable SQLite integration tests compare virtual
Budget/forecast/grid/reporting reads with persisted dismissal, overridden amounts,
idempotence, existing later pending rows, exhaustion, one-time/inactive schedules,
flag transitions and reconciliation exclusion.

Report review (#0369) is a pure function with 100% line and branch coverage.
Its tests exercise HTML5 tree repair, malformed syntax, escaped and computed
JavaScript names, CSS URL tokens, data resources, and exact runtime allowlists.
This suite verifies the reviewer; browser isolation needs separate boundary tests.

### Database files in the desktop app (#0426)

`backend/tests/test_dbfile.py` checks `app/dbfile.py` against disposable files:
a text file, a SQLite file that is not midinero's, one at a revision from a
newer build, one behind head and one at head, each left byte-for-byte unchanged
(and with no `-wal`/`-shm` or lock file created); a lock that refuses the check,
`app.migrate` and a server's lifespan while another process holds it; the
`hold` helper keeping the lock from its answer until stdin closes, and refusing
at once a lock another process holds; and a
failed upgrade — a view that makes `0028` fail after `0027` has run — leaving the
file at `0026` with its old columns.

`desktop/e2e/files.spec.ts` checks `desktop/src/files.js` without launching:
the default directory, the recent list and its missing entries, which file opens
at launch (including the default when the last file is gone), the settings-copy
rule, the title, and Replace's move to the trash (one folder, every file put
back when a move or the trash fails). `desktop/e2e/switching.spec.ts` drives
the real shell. The native dialogs, message boxes and `shell.trashItem` are
replaced in the main process (a test chooses the path and reads what would have
been shown), and menu items are clicked by id; the stubbed trash also asks
another process whether the replaced file's lock is free. It covers New, Open,
Open Recent and relaunch with each file keeping its own data, both dialogs
starting in the default directory, the file left behind having no
`-wal`/`-shm`, Replace moving a file and its sidecars to the trash in one folder
while the lock is held, a trash that fails leaving every file in place and the
lock free, refusing to replace the open file or a locked one, refusing a text file, a foreign SQLite file, a newer file, a locked file
and one a real `app.serve` backend has open (each unchanged, the previous file
still open), the sandbox on a switched-to file, the failure page after that
backend crashes, and an old database opened from the menu leaving the settings
file at its defaults. Every file is a `*.test.db` in the test's own temporary
directory, so the runner's database is never written.

### Backup and restore (#0452)

`backend/tests/test_backup.py` covers `app/backup.py` on disposable files: the
naming rules (the test suffix kept, two same-name databases in separate
subfolders, `-2` on a taken name) and retention (five newest per reason, a
manual backup and another database's names never pruned) as pure functions; a
copy that is verified, mode 600, in `journal_mode=DELETE`, holding rows still
in the source's `-wal`, with no partial or sidecar left; a copy taken while
another thread commits in a loop, which holds every row committed before it
began and only whole transactions; a source whose lock another backend holds;
refusal of the source and each sidecar as destination, an existing file without
`--overwrite`, a missing, foreign or newer source, a missing folder and a full
disk; failures during verification and during the write leaving nothing; the
CLI's verdict line; automatic backups being unavailable without a folder,
pruned, never pruning a locked file, and failing with a reason; `GET
/api/backups`; `app.migrate` backing up a file behind head, taking none at head,
for a new file, with `MIDINERO_UPGRADE_BACKUP=0` or without a folder, and
stopping before the upgrade when the backup fails; and the summary
`app.dbfile check` adds. Every source and destination is a `*.test.db`:
`conftest.py` sets `MIDINERO_DISPOSABLE_ONLY=1`, and a test checks the refusal.

`desktop/e2e/files.spec.ts` checks the shell's backup rules without launching:
the default backup name and folder, the remembered folder, the sidecar refusal,
the automatic backups subfolder (the same SHA-256 rule as the backend), where
Restore's dialog starts, the confirmation text, and `restoreDatabase` over
injected I/O with a failure forced at the lock, the copy, the start and the
trash. `desktop/e2e/backup.spec.ts` drives the real menu items with the same
stubs as `switching.spec.ts`: a backup taken while the app stays usable,
verified and owner-only, the next dialog starting where the last backup went,
the open file and its sidecars refused, a name the shell added `.db` to never
overwritten; a restore that is cancelled, one that replaces the open file and
trashes the previous one only after, the backup left unchanged; restore
refusing a text file, a newer file, a locked file and the open file; a restore
whose migration fails reopening the previous file with its data; and an old
file backed up before its upgrade, Open… refusing that backup, and restoring it
taking no second backup.

### Unattended chat workflows (#0490)

`test_chat_playbook_workflows.py` starts the app and a controlled MCP gateway
on ephemeral loopback ports. Each test migrates a fresh `workflows.test.db`
and uses its own `*.test.json` settings. Pydantic AI calls a scripted local
model through the normal chat agent build. The fixture driver posts messages,
reads SSE and submits approvals through the app APIs. The gateway implements
the reviewed file handoff contract with tool-result resource links and
session-scoped binary `resources/read`. A non-browser export exercises the
same contract, including the registration opt-in and rejection of a URI
mentioned only in text. The fixture simulates sign-in and MFA without opening
a real browser or using a live institution, credentials, a model provider,
or manual interaction.

- **Statement handoff.** The cold fixture reaches one MCP review and asks
  for a procedure after two model requests. The warmed fixture recalls the
  approved revision, makes four authorized browser calls without per-call
  prompts, and reaches one attachment review in five model requests. The
  driver compares the ordinary preview with a direct upload and commits it
  separately. It checks the matched account, dates, exact rows and repeat
  warning. A second commit adds zero rows. The script exercises invalid,
  oversized and interrupted responses, expired capture, cancellation,
  changed registration, foreign selection, wrong tab and stale browser
  controls. It checks that synthetic PII and resource handles stay out of
  model requests and logs.
- **Monthly reconciliation.** The cold fixture reads a balance and asks
  which check to run. The warm fixture uses three model requests and two
  reads to report a 25-cent discrepancy across three January entries,
  without altering the ledger. A separately reviewed revision changes the
  report order on the next fresh turn. Other accounts and months are seeded
  with distractor entries. The driver checks explicit, alias and local text
  recall, scope and access gates, and stale or expired draft decisions.

The separate policy and curation assertions cover registration scope, tool
exceptions, dispatch rechecks, same-turn recovery from a reported stale
reference, stopping after a lost reply, authentication pauses, draft provenance
when a service changes, restart and database-binding behavior,
archive/republish concurrency, and stale references. These tests run under
`make backend-test` alongside the browser, frontend and documentation gates.

## Reduced real-export fixtures

Some derivations are only worth trusting against the shape of the data they
were written for.

`backend/tests/fixtures/heloc_credit_line.qfx` (and its overlapping companion)
reproduce the _shape_ of a real HELOC export rather than its data:
the `BANKMSGSRSV1` container with `ACCTTYPE=CREDITLINE`, a negative ledger
balance and a negative available balance, a negative draw, a positive payment,
and a zero-dollar rate-change event. Every identifying field is a fixed
substitute — no account identifier, individual name, address, contact detail or
credential — because the fixture's job is to pin the sign convention and the
container, not to carry a real facility's numbers.

`checking.qfx` and `chase_credit.qfx` use fictional identifiers and three
transactions each to exercise statement parsing, account binding, reimport,
and opening balances.

Reduce a real export this way whenever a derivation's correctness depends on the
shape of a third party's file. Never point a test at production; re-validating
a contract against live data is a **read-only** exercise (see
[`database.md`](database.md)).

## Coverage policy

- **Derivation modules**: every module in the `DERIVATIONS` list of
  `scripts/run_tests.py` (`app/money.py`, `app/recurring.py`,
  `app/budget.py`, `app/report_review.py` and the rest) must reach **100%
  coverage**, and every new derivation module joins that list. Enforced by
  `scripts/run_tests.py backend`, using the exact missed line and branch counts
  from the JSON report.
- **Overall**: ≥ **90%** coverage on `app/` source. Enforced by the
  `fail_under = 90` setting in `backend/pyproject.toml`.
- Branch coverage is on (`branch = true`), so both figures are coverage.py's
  combined line-and-branch results.
- `backend/pyproject.toml` omits from the denominator the thin bootstrap wiring
  (`app/config.py`, `app/db.py`, `app/main.py`), whose branches are
  integration-only (e.g. `db_ok`'s real connection path); the test-support
  helper; and the MS Money read path. MS Money tests use small CSV exports
  and stub the Java decoder. Full decoder coverage requires a redistributable
  `.mny` fixture and a JVM. The derivation cores of the importer (`app/mnymoney/schema.py`,
  `app/mnymoney/bills.py`) stay in the 100% gate.

Coverage is **not** a substitute for well-chosen tests — it is a floor that
prevents silent regressions in the math that money correctness depends on.

## Naming conventions

- Test modules mirror the module under test: `app/money.py` →
  `tests/test_money.py`; `app/main.py` → `tests/test_health.py` (by route
  behaviour); frontend: `src/utils/money.ts` → `src/utils/money.test.ts`.
- Integration tests carry `pytest.mark.integration`. The general suite lives in
  `tests/test_integration.py`; a feature with its own lifecycle may take its own
  file (e.g. `tests/test_heloc_integration.py`,
  `tests/test_application_settings_integration.py`), which must bring its own
  `_clean_db` fixture listing the tables it touches.
- **Every test has its own settings file** (#0425). App-wide settings live in
  a JSON file, not the database, so `tests/conftest.py` sets
  `MIDINERO_SETTINGS_FILE` to a fresh `*.test.json` under a temporary directory
  for every test (the `_own_settings_file` fixture, which a test can take to
  read the path) and refuses at collection one that breaks
  `scripts/disposable_db.py`'s name rule. A subprocess a test starts must pass
  it on, as `test_migrations.py::_migrate` does; a session check fails the run
  if the checkout's own `settings.json` appeared. `tests/test_settings_file.py`
  covers creation, broken files, the one-time copy in `app.migrate` and the
  lifespan ordering, each with its own disposable database and settings file.
- **Stored settings are process-global, so they are reset between tests.**
  `app/runtime_settings.py` keeps one snapshot per process — that is what lets
  `app/clock.py` stay synchronous — so `tests/conftest.py` installs an autouse
  fixture restoring the built-in defaults around every test, and a `stored_settings`
  fixture for a test that needs a particular value. A test that goes through the
  HTTP app writes the settings **row** instead (`_store_settings` in
  `tests/test_integration.py`), because the per-request middleware reloads the
  snapshot from that row — which also makes the fixture exercise the same path a
  save from the Settings page takes. A test whose subject is a retired
  environment variable must also point `runtime_settings._REPO_ROOT_ENV` at a
  path that does not exist: a developer's real `.env` would otherwise decide
  whether "still set" is true.
- Tests for gate scripts import the script's pure helpers directly (e.g.
  `tests/test_check_cooldown.py`) and never hit the network.

## MS Money import fixtures

Synthetic tables exercise parser boundaries, source-label hierarchy and
punctuation, and category conflicts. API tests use a disposable database
to verify label mapping, atomic commit, and the one-import rule. Vue tests
cover the preview, conflict resolution, and completed-import screen.

## Budget and report tests

Stored-history regression coverage (#0382) verifies that session/message/turn
GETs remain readable without model credentials while creation, session writes
and model requests retain their 503 guard. Browser report cases use real metadata
reads, and the copied package opens/prints/exports stored reports before sign-in.
The container runtime check also reads empty stored history without a model.

Budget component tests verify masking, preset requests, exact API amounts,
spending-only display, modal save/cancel/failure behavior and exact drill-down
scope (#0388). Browser tests click the actual canvas bars and check persisted
label choices and refund exclusion. Browser tests exercise the actual API at 1280px and
560px widths; the Electron smoke opens Budget and drills into ledger results
against its own disposable database. The browser runner starts both servers
on ephemeral loopback ports and sets `MIDINERO_E2E_BASE_URL`,
`MIDINERO_E2E_API_TARGET`, and Vite's `MIDINERO_API_TARGET` for its own processes.
For manually managed test servers, Playwright defaults to ports 5173 and 8000.

Report storage integration tests (#0369) use disposable SQLite files to verify
session/turn ownership, archive isolation, session cascades, turn deletion,
review refusal, optimistic revision conflicts with concurrent connections,
rollback, UTF-8 size checks and retention of the newest 50 revisions. Migration
tests compare existing chat and account rows before and after `0014_chat_reports`.

Report browser boundary tests deliberately bypass review through the
test-mode helper, then observe requests at Playwright's network interception
boundary. They verify chart rendering and masking, versioned runtime SHA-256
digests, opaque DOM/storage isolation, blocked API/external loads, WebSockets,
workers, and self/top/popup/link/form/refresh navigation. An existing synthetic
local HTML file tests file navigation without touching private files.
`app/report_frame.py` is in the 100% derivation gate.

`desktop/e2e/report-boundary.spec.ts` repeats rendering, app API, external and
local-file escape checks in Electron. It records external-browser launches and
asserts none occur. The test supports `MIDINERO_BUNDLE`; after `make desktop`,
`./scripts/run-bundle-check.sh e2e/report-boundary.spec.ts --grep 'built report runtime'`
launches a relocated copy with its bundled interpreter, parser dependencies and
frontend runtime. If Playwright fails, the runner prints the end of the
disposable backend log and the available disk space before removing the copy.
A normal checkout run uses `node scripts/run-desktop-tests.mjs
e2e/report-boundary.spec.ts`.

Report tool tests (#0370) cover exact pre-validation audit arguments, invalid
model calls, failed reviews/edits, stale revisions, cancellation, cross-session
isolation, unexpected database failures and terminal audit outcomes. A simulated
host reports render errors, successful revisions and late feedback through the
same service; no browser is claimed by those integration tests. Pure protocol
tests cover minified-line continuation without dropped characters, edit growth
in UTF-8 bytes and bounded untrusted diagnostic output. `report_protocol.py`
is in the 100% derivation gate. Frontend activity tests distinguish saved but
unverified report artifacts from approval-gated financial writes.

Report viewer checks (#0371) use the actual main-area route and browser feedback
API. `frontend/e2e/report-view.spec.ts` covers chat/history entry points, active
chat update navigation (with a synthetic SSE response, no model call), retained
revision selection, diagnostics, mask reloads, blocked inner navigation, print
message targeting, and saved HTML opened from `file:` in an offline context. A second saved-file case
triggers navigation, image loads and fetches while online with interception
active, proving its meta CSP prevents requests independently of offline mode.
It renders the exact exported inner document to a two-page Chromium PDF to
verify the explicit page break; this is document pagination evidence, not an
automated OS print dialog. Print functions are intercepted before the bridge
captures them to prove both live and offline buttons target the report.

`desktop/e2e/report-view.spec.ts` launches a copied self-contained bundle and
checks rendering, masking, print relay, completed native HTML downloads,
blocked navigation, and reopening from stored history after a full process
restart. The copied-bundle suites on macOS and Windows both include this spec
and `workflow-help.spec.ts`. Run the report viewer spec alone on macOS after
`make desktop` with
`./scripts/run-bundle-check.sh e2e/report-view.spec.ts --grep 'packaged report viewer'`.
The restart check requires a different HTTP origin and proves the relaunched
window starts unmasked (#0424). The test-only report fixture
endpoint can append a revision with an expected-revision check; production
mounts no such write route.

The amount mask is in-memory UI state (#0424). Store and `MaskToggle` tests
cover starting unmasked, toggling without any API request or browser storage,
and a fresh store starting unmasked; backend tests prove `mask_amounts` is
neither served nor writable and that migration `0027` drops it.
`frontend/e2e/privacy.spec.ts` proves the sidebar toggle masks a report frame,
survives in-app navigation, makes no settings request, and that a reload starts
unmasked.

Windows installer input and compiler verification tests (#0352) check manifested
platform/version/runtime requirements and rejection/removal of a corrupted
compiler download. They do not simulate a successful Windows installation.
`scripts/run-windows-installer-check.mjs` verifies test-only identity and artifact
digests, then runs `desktop/e2e/installer.spec.ts` with isolated program/data
paths and a disposable database. That test installs, creates synthetic state,
upgrades to a newer application version, and uninstalls while checking that the
database is retained byte-for-byte. It removes developer tools from the
application's PATH. The harness disables Corepack's download prompt; the
installed app itself uses only its bundled runtime. The Windows packaging job
runs this lifecycle. Its test-identity installers use `lzma2/fast` to shorten
compilation. The Windows copied-bundle check also issues a repeated quit request
and checks that shutdown clears the disposable database's SQLite sidecars. On
failure, the runner reports the backend's shutdown log from its disposable
workspace. The backend tests also exercise reaching lifespan shutdown with an
HTTP response still open when the desktop pipe closes.

Workflow help (#0349) tests cover the preference migration/default, ReadOnly
operational access, independent and concurrent dismissals, invalid topics,
persistence in fresh sessions, and unchanged financial rows. The normal browser
fixture dismisses the three guidance topics after clearing the database so
onboarding does not block unrelated scenarios. `test.use({ autoWorkflowHelp:
true })` opts guidance scenarios into first-use behavior.
`frontend/e2e/workflow-help.spec.ts` checks the three explanatory examples,
keyboard tooltips, Enter/Escape, native dialog focus containment and return,
independent persistent dismissal, manual reopening and failed saves. It compares
account and schedule responses before/after help interactions.
`desktop/e2e/workflow-help.spec.ts` uses a copied self-contained package to verify
a dismissal survives a full restart on a different port while an unrelated topic
still opens automatically and dismissed help remains available on demand.

The shared Playwright fixture guards both its standalone API context and the
browser context's `page.request`: API and test-support URLs must use the
configured backend or the test frontend origin (#0373). Existing specs honor
`MIDINERO_E2E_API_TARGET`; hardcoded dev origins are rejected before transport
when running against an isolated target. This guard complements the disposable
database runner; it does not authorize using a dev database for tests.

Recurring transfer coverage (#0387) uses synthetic schedules and disposable
SQLite files. Pure/property tests verify paired date/amount conservation and
overrides. Integration tests cover account filtering, Budget exclusion,
finite/overdue advancement, atomic linked entry, future-ledger projection,
manual reconciliation, migration constraints and legacy destination defaults.
Agent tests verify destination approval/refusal and exported legs; frontend
tests cover explicit destination selection and shared occurrence hiding.

Payee-free transfer coverage also verifies the dedicated New transfer button,
creation/edit/entry without a payee, no synthetic payee rows, and nullable-payee
migration preservation of entered/pending occurrences, overrides and ledger links.
