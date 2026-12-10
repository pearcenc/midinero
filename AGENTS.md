# engineering agent guide

This repository is **midinero**, a single-user personal finance app with a
self-contained MS Money importer in `backend/app/mnymoney/`.

> **Read this before touching anything database-shaped.** The app keeps all of
> its data in **one SQLite file** and ships as a **desktop app**: an Electron
> shell that owns the backend process, with a per-user application directory
> and a self-contained runtime payload (`make desktop`). The same backend also
> serves the API and the built SPA over plain HTTP from one uvicorn. The
> `X-Tailscale-*` identity path still resolves a role when something in front
> supplies one — unadvertised, and downstream of the loopback bind `app/bind.py`
> enforces. The product is named `midinero` and uses the `MIDINERO_`
> environment prefix. The design is in
> [`docs/`](docs/architecture.md); the documents change with the code — see
> *Keeping the documentation current*, below.

## What lives where

```
backend/       uv-managed FastAPI service (Python 3.14, SQLAlchemy 2, aiosqlite)
frontend/      pnpm-managed Vue 3 + Vite + TypeScript (strict) + ECharts app
desktop/       pnpm-managed Electron shell: the window and the backend process
deploy/        what runs the published image: the container entrypoint
docs/          the engineering guideline documents, incl. docs/issue-tracking.md
issues/        one file per item (feature/story/bug); type/importance/state in the filename
scripts/       repo-wide gate scripts (lockfile, cooldown, tests, docs)
.github/       GitHub Actions definitions (temporarily paused)
Dockerfile     the deployment image: API + built frontend + decoder in one process
```

## Working with this code

The engineering standards below govern how **all** code in this monorepo is
written, tested, linted, and kept secure. They are enforced by `scripts/` and
the CI definition (`.github/workflows-disabled/ci.yml`) and are normative.
While GitHub Actions is paused, run the gates locally. Keep them in one piece — `scripts/check-docs.py`
fails if any required section goes missing.

Quick start is in [`README.md`](README.md). A couple of setup notes:

- Backend: `cd backend && uv sync --frozen`, `cp ../.env.example ../.env`,
  `make -C .. migrate`, then `uv run uvicorn app.main:app --reload`. For a database
  with realistic data and no real data in it, `make demo-db` (#0421).
- Frontend: `cd frontend && pnpm install --frozen-lockfile && pnpm dev`.
- Run the local gates before pushing (mirror CI): the `ruff`/`mypy` group in
  `backend/` and the `eslint`/`prettier`/`vue-tsc`/`vitest` group in `frontend/`
  (see [`docs/linting.md`](docs/linting.md)).

### Code comments

A code comment says **what the code does**, or why a line is the way it is when
that is not obvious. One to three lines. Reference the issue number for history
rather than retelling it — the narrative belongs in `issues/`, where the files
are expected to be long, not beside the fix.

```toml
# Good: imported at module scope by pyvisor_client, so it must be outside the
# dev group — the image builds --no-dev (#0229).
"httpx==0.28.1",
```

Do not write multi-paragraph comments recounting how something broke, what was
tried first, or what the failure looked like. A reader who wants that follows
the issue number.

## Engineering standards

- [`docs/architecture.md`](docs/architecture.md) — monorepo layout, strict
  layering, the `Decimal`/integer-minor-units money rules, the single-user no-auth
  decision, the **configuration split** (what lives in `app/config.py`, what
  stays with the database on the per-file `application_settings` row, and what
  is app-wide in the settings file, #0425 — one source of truth per setting and
  no secret ever served), the pre-1.0 "no backwards
  compatibility" guarantee (drop the schema and rebuild contracts freely until
  v1.0), and the pure derivation-function rules used by the app.
- [`docs/ai-chat.md`](docs/ai-chat.md) — the chat agent's internals: the
  allowlisted tool set and what each build registers, the classify-or-clarify
  workflow, read-only SQL analysis, the sandbox contracts, agentic memories, the
  approval/refusal path, and the SSE event protocol.
- [`docs/testing.md`](docs/testing.md) — "derivations are pure functions,
  unit-tested" doctrine, property testing with `hypothesis`, the SQLAlchemy
  integration-test pattern against a disposable SQLite file, and the coverage
  policy (100% on derivation modules, ≥90% overall).
- [`docs/linting.md`](docs/linting.md) — ruff (lint + format) and mypy strict
  on the backend; ESLint + Prettier + `vue-tsc` on the frontend; local gate
  hooks and the CI enforcement mapping.
- [`docs/supply-chain.md`](docs/supply-chain.md) — OSV.dev scanning
  (`uv audit` + `osv-scanner`), checksum/hash pinning via the committed
  lockfiles, and the 7-day release cooldown policy (including the CVE-patch
  allowlist bypass).
- [`docs/issue-tracking.md`](docs/issue-tracking.md) — one file per item in
  `issues/`, with type (`feature`/`story`/`bug`), importance and state encoded in
  the **filename** (a `git mv` on change, never duplicated in the body); how a
  feature issue is broken into dependency-ordered story issues, and the
  importance-rubric + ordering rules.
- [`docs/database.md`](docs/database.md) — the database: **one SQLite file**
  named by `MIDINERO_DATABASE_URL` (and defaulted by `app/appdir.py`, #0311), the pragmas set on every connection, the
  one-baseline migration path, and the one rule — **a test never
  opens the database somebody uses, or the settings file
  somebody uses**, enforced as name rules (`*.test.db`, `*.test.json`) in
  `scripts/disposable_db.py` (#0301, #0425). **Read `docs/database.md` before
  touching a database.**
  - **Querying the database fast:** it is a file. `sqlite3 midinero.db` reads
    it; go through `app/repositories.py` to write it.
  - **"Check the logs"** = the `make dev` runtime output at
    `/tmp/midinero-dev/{backend.log,frontend.log}` (see `docs/database.md`
    § *Runtime logs*). That is the running-app stdout/stderr, distinct from the
    chat data in the database.

## Keeping the documentation current

**An architecturally significant change is not finished until the documents that
describe it are updated in the same commit.** These documents are the
authoritative standard, not a description of history — a stale one actively
misleads the next reader, human or agent, and CI cannot catch a claim that has
quietly become false.

Write them in the present tense: they describe the current design, not how it
got there. History belongs in `issues/` and the commits that cite them. Do not
rewrite a section for a change that has not landed, and do not leave one
standing after it has.

A change is architecturally significant if it does any of the following:

- adds, removes, or renames a **module, package, layer, or route group**, or
  moves responsibility between them;
- changes a **layering rule** or introduces a path that bypasses one (a new
  connection, pool, credential, or client that does not go through the existing
  seam);
- adds or changes a **database, schema, reporting view, or migration** that other
  code or an operator has to know about;
- adds, removes, or re-gates an **agent tool**, capability toggle, approval
  path, or safety gate;
- moves a **setting** between `app/config.py`, the per-file
  `application_settings` row and the app-wide settings file, or changes who may
  write one;
- changes a **stated invariant, contract, or default** — money handling,
  masking, API shape, SSE frame, event protocol, or a documented default value;
- changes how the app is **run, tested, linted, or promoted** (commands, gates,
  budgets, evaluation criteria).

Ordinary bug fixes, refactors inside a module, styling, and test-only changes
are not.

When one applies, update the affected document(s) below, and re-render any
diagram whose subject changed:

| If you changed… | Update |
|---|---|
| layout, layering, money rules, data model, UI tokens, non-goals, configuration (a setting moving between `config.py`, the settings row and the settings file) | [`docs/architecture.md`](docs/architecture.md) |
| agent tools, chat orchestration, approvals, memories, SSE frames | [`docs/ai-chat.md`](docs/ai-chat.md) |
| connections, pragmas, migrations, the reporting views and authorizer | [`docs/database.md`](docs/database.md) |
| test layout, coverage policy, fixtures | [`docs/testing.md`](docs/testing.md) |
| lint/format/typecheck config or the CI mapping | [`docs/linting.md`](docs/linting.md) |
| dependencies, pinning, scanning, cooldown | [`docs/supply-chain.md`](docs/supply-chain.md) |
| planned work or its order | [`ROADMAP.md`](ROADMAP.md) — forward-looking only: delivered work leaves it in the delivering commit, which carries its history |

Diagram sources live in `docs/assets/*.d2` next to their rendered SVGs;
`make docs-diagrams` re-renders every one (D2, `--theme=6 --layout=elk`). Commit
the regenerated SVG alongside its source — a diagram that contradicts the prose
is worse than no diagram.

`make check-docs` verifies two mechanical things: that the required section
headings still exist, and that every relative Markdown link in `README.md`,
`AGENTS.md`, `CLAUDE.md`, `ROADMAP.md`, `docs/` and `issues/` resolves to a file
that exists. That second check is why a `git mv` closing an item cannot silently
strand the roadmap link that names its old filename.

It cannot tell you a paragraph has gone stale, so **the staleness check is
yours**: before opening a PR, re-read the sections your change touches and
correct what is no longer true, including claims you did not write.

## Safety

Never pass an MS Money password via argv, logs, output, or commit messages.
Never send PII to an LLM or web search, except for the chat-upload exception
below. This applies to user prompts,
conversation history, tool arguments and results, and generated
outbound queries. PII includes names of
private individuals, email addresses, phone numbers, home/work addresses,
account/card/routing numbers, government identifiers, credentials, and secrets.
Financial data is not PII for this rule: configured LLMs and web-search queries
may receive transaction and aggregate amounts, dates, merchant/vendor names,
payee and statement descriptions, and credit-card transaction details useful for
identifying a merchant. The AI chat agent should use those allowed details to
research ambiguous transactions, including inferring transaction geolocation and
travel patterns when that helps classification. If PII may be present, sanitize
it or stop before making the model or search call.

**The one exception is files the user uploads into a chat (#0411, #0412).**
Statements and receipts contain names, addresses and account numbers, and the
user chose to give them to the agent. An upload, and sandbox output derived from
it, may be sent to the configured LLM. The agent works on an upload in the
sandbox by default and prints only what the answer needs; it sends the raw file
to the model only for a reason the sandbox can't meet, such as reading a photo
with `view_image`, whose required `reason` is audited. The exception covers the
configured chat LLM and nothing else: no PII from an upload goes into a
web-search query, an agent memory, or any other outbound
path. It rests on model guidance and the audited reason, not on server-side
redaction.
