# midinero backend

uv-managed FastAPI service (Python 3.14, SQLAlchemy 2 async + aiosqlite,
Alembic migrations).

```sh
uv sync --frozen              # reproducible install (verifies hashes in uv.lock)
cp ../.env.example ../.env    # root, gitignored: MIDINERO_* settings
uv run python -m app.migrate  # create or upgrade ../midinero.db
uv run python -m app.serve    # or: uv run uvicorn app.main:app --reload
```

The database is **one SQLite file**: `MIDINERO_DATABASE_URL`, defaulting to
`midinero.db` beside the checkout. A test path uses a disposable `*.test.db`
the runner creates and deletes, and cannot open anything else
(`scripts/disposable_db.py`). See [`docs/database.md`](../docs/database.md).

Health check: `GET /health` → `{"status": "ok", "db_ok": bool, "agent_sql": {…}}`.
The API lives under `/api`.

See [`docs/`](../docs/) for the engineering standards (architecture, testing,
linting, supply-chain), which are enforced by `scripts/` and CI.
