# midinero — common developer tasks
#
# Targets wrap the repo gates and dev-server lifecycle so backend (uv) and
# frontend (pnpm) steps are one command each.
#
# Database model (see docs/database.md): one SQLite file. `make dev` uses the
# app's own (midinero.db); every test path uses a disposable `*.test.db` the
# runner creates and deletes. There is nothing to start and nothing to guard
# against (#0301).

.PHONY: dev dev-down dev-status image migrate backend-install backend-lint \
        demo-db desktop-dev-demo \
        backend-format-check backend-typecheck backend-test \
        frontend-install frontend-lint frontend-format-check frontend-typecheck frontend-test \
        desktop-install desktop-lint desktop-format-check desktop-typecheck \
        desktop-build desktop desktop-dev desktop-test desktop-check \
        payload payload-check sandbox-fetch sandbox-test \
        lint format-check typecheck test e2e check-docs docs-diagrams check all supply-chain install-hooks

# ---- dev servers -----------------------------------------------------------

## Migrate the application database, then start backend + frontend dev servers
## (waits until both are ready)
dev:
	./scripts/dev.sh

## Stop backend + frontend dev servers
dev-down:
	./scripts/dev-down.sh

## Show which dev ports are currently in use
dev-status:
	@echo "backend :8000 -> $$(lsof -ti :8000 2>/dev/null | wc -l | tr -d ' ') process(es)"
	@echo "frontend :5173 -> $$(lsof -ti :5173 2>/dev/null | wc -l | tr -d ' ') process(es)"

# ---- the container image ------------------------------------------------

## Build the web-server image locally from the committed lockfiles. Tag with
## `make image IMAGE=midinero:something`. CI also builds and checks it;
## main pushes publish to GHCR; version tags also stage a release image archive.
image:
	docker build -t $${IMAGE:-midinero:dev} .

# ---- the database --------------------------------------------------------

# The synthetic demo household (#0421): gitignored, and never anybody's data.
DEMO_DIR ?= $(CURDIR)/demo
DEMO_SEED ?= 421

## Write a fictional household's database and QFX statements to $(DEMO_DIR).
## Refuses if either is already there; move the directory aside to start again.
demo-db:
	cd backend && uv run python -m app.demo_db "$(DEMO_DIR)" --seed $(DEMO_SEED)

## Bring the application database (midinero.db, or MIDINERO_DATABASE_URL) to
## head. `make dev` does this for you; this is for doing it on its own.
migrate:
	cd backend && uv run python -m app.migrate

# ---- backend ---------------------------------------------------------------

backend-install:
	cd backend && uv sync --frozen

backend-lint:
	cd backend && uv run ruff check .

backend-format-check:
	cd backend && uv run ruff format --check .

backend-typecheck:
	cd backend && uv run mypy app/

# Runs the backend suite (unit + integration) against a disposable SQLite file
# the runner creates and deletes. scripts/disposable_db.py refuses anything not
# named `*.test.db`, which is what keeps a test out of the app's own database.
backend-test:
	$(TEST_RUNNER) backend

# ---- the local Python sandbox (#0397) ---------------------------------------

## Download and verify the pinned Pyodide files and this host's Deno into
## sandbox/vendor/ (gitignored). `make dev` runs it; it is a no-op once done.
sandbox-fetch:
	python3 sandbox/fetch.py

## Run the harness and the host-boundary tests under the Deno host's own flags.
sandbox-test:
	$(TEST_RUNNER) sandbox

# ---- frontend --------------------------------------------------------------

frontend-install:
	cd frontend && pnpm install --frozen-lockfile

frontend-lint:
	cd frontend && pnpm lint

frontend-format-check:
	cd frontend && pnpm format:check

frontend-typecheck:
	cd frontend && pnpm typecheck

frontend-test:
	cd frontend && pnpm test

# ---- desktop (#0312) -------------------------------------------------------

desktop-install:
	cd desktop && pnpm install --frozen-lockfile

desktop-lint:
	cd desktop && pnpm lint

desktop-format-check:
	cd desktop && pnpm format:check

desktop-typecheck:
	cd desktop && pnpm typecheck

# The shell serves the built SPA from the backend it starts, not a dev server:
# the renderer is a browser pointed at the app (#0310), so the bundle has to
# exist before there is anything to point it at.
desktop-build:
	cd frontend && pnpm build

## Launch the app from this checkout: build the frontend, then open the Electron
## shell against a backend it starts itself. Uses this checkout's database
## (#0311). This is for developing the shell; `make desktop` builds the app.
desktop-dev: desktop-build
	cd desktop && pnpm start

## Launch Electron dev against the demo database, with its own app directory.
desktop-dev-demo: desktop-build
	@test -f "$(DEMO_DIR)/midinero.db" || \
	  { echo "Run make demo-db first." >&2; exit 1; }
	cd desktop && MIDINERO_APP_DIR="$(DEMO_DIR)/app" \
	  MIDINERO_DATABASE_URL="sqlite+aiosqlite:///$(DEMO_DIR)/midinero.db" \
	  pnpm start

# Launches the real application through Playwright's Electron driver, against a
# disposable *.test.db and its own application directory.
desktop-test:
	node scripts/run-desktop-tests.mjs

## Assemble the self-contained runtime payload the bundle carries (#0313): a
## standalone CPython with the locked dependencies, the migrations as files, the
## built SPA, the verified decoder, and a jlink JRE. Needs a JDK with jlink.
payload: desktop-build
	python3 scripts/build_payload.py

## Run the payload the way a copied bundle does — no Python, uv, java or javac
## on PATH — and check it serves and works read-only.
payload-check:
	./scripts/run-payload-check.sh

# ---- the application bundle (#0314) ----------------------------------------

## Build the desktop application: the built SPA, the runtime payload, and the
## Electron shell, assembled by @electron/packager into
## desktop/dist/midinero-darwin-arm64/midinero.app.
##
## What it is for: copying somewhere and double-clicking. It is NOT a release —
## it is unsigned and unnotarized (a copy that arrives from elsewhere will
## prompt Gatekeeper; clicking through is the accepted answer until signing
## lands), and it is built for this host's architecture, because the payload
## carries native extensions and a JRE. macOS only; Windows has its own build
## and check (README.md § The desktop app).
desktop: payload
	cd desktop && pnpm bundle

## Copy the bundle somewhere else and launch it from there — the check that
## catches a path baked in at build time. Builds one first if there is none.
desktop-check:
	./scripts/run-bundle-check.sh

# Run the e2e (Playwright) suite against a fresh disposable SQLite file. The
# runner creates it, starts a backend and Vite on ephemeral ports, and cleans up.
e2e:
	$(TEST_RUNNER) e2e

## Audit all dependency files and enforce the lockfile and cooldown policies.
supply-chain:
	python3 scripts/check_supply_chain.py

## Opt in to the committed pre-push gate; existing hook configurations are preserved.
install-hooks:
	python3 scripts/install_hooks.py

# ---- aggregates ------------------------------------------------------------

lint: backend-lint frontend-lint desktop-lint
format-check: backend-format-check frontend-format-check desktop-format-check
typecheck: backend-typecheck frontend-typecheck desktop-typecheck

TEST_RUNNER = uv run --directory backend --frozen python ../scripts/run_tests.py

## Shared native gate: Deno harness, backend coverage, frontend unit tests,
## browser E2E, and the Electron checkout suite.
test:
	$(TEST_RUNNER)

check-docs:
	python3 scripts/check-docs.py

## Re-render every docs/assets/*.d2 source to its SVG (D2 + theme 6, ELK layout).
## ELK rather than TALA: the TALA plugin stamps an "UNLICENSED COPY" watermark
## across its output. Requires `d2` on PATH.
docs-diagrams:
	@command -v d2 >/dev/null || { echo "d2 not found on PATH"; exit 1; }
	@set -e; for src in docs/assets/*.d2; do \
		base=$${src%.d2}; \
		echo "d2 --layout=elk $$src"; \
		d2 --theme=6 --layout=elk "$$src" "$$base.svg"; \
	done

## Everything except the DB-backed integration/e2e suites
check: supply-chain lint format-check typecheck frontend-test check-docs

## Full macOS gate, including the native payload and copied app bundle.
all: check test payload-check desktop-check
