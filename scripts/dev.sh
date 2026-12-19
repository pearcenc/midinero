#!/usr/bin/env bash
# Start the midinero dev servers (backend uvicorn on :8000 + frontend vite on
# :5173) and wait until both are ready. Stop them with scripts/dev-down.sh (or
# make dev-down).
#
# The database is the app's own file — `midinero.db` beside the checkout, or
# wherever MIDINERO_DATABASE_URL points (#0301).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

PID_DIR="${MIDINERO_PID_DIR:-/tmp/midinero-dev}"
mkdir -p "$PID_DIR"
BACKEND_PID="$PID_DIR/backend.pid"
FRONTEND_PID="$PID_DIR/frontend.pid"
BACKEND_LOG="$PID_DIR/backend.log"
FRONTEND_LOG="$PID_DIR/frontend.log"

# The local Python sandbox's pinned Pyodide and Deno (#0401). A failed fetch
# leaves the sandbox unavailable, not the app.
echo "> fetching the local sandbox's pinned files"
python3 "$REPO_ROOT/sandbox/fetch.py" || echo "  warning: sandbox fetch failed; pyodide stays unavailable" >&2

# Free the ports of anything that may already be listening on them. First, so
# an old dev backend has released the database's lock before migrating (#0426).
stop_ports() {
  for port in 8000 5173; do
    local pids found
    found=$(lsof -ti ":$port" 2>/dev/null) || true
    if [ -n "$found" ]; then
      echo "$found" | xargs kill 2>/dev/null || true
    fi
  done
  sleep 1
}
stop_ports
rm -f "$BACKEND_PID" "$FRONTEND_PID"

echo "> migrating the application database to head"
(cd "$REPO_ROOT/backend" && uv run python -m app.migrate)

echo "> starting backend (uvicorn on :8000)"
(
  cd "$REPO_ROOT/backend"
  nohup env MIDINERO_HOST=127.0.0.1 MIDINERO_PORT=8000 uv run python -m app.serve \
    >"$BACKEND_LOG" 2>&1 &
  echo $! >"$BACKEND_PID"
)
for i in $(seq 1 90); do
  if curl -sf http://127.0.0.1:8000/health >/dev/null 2>&1; then
    echo "  backend up"
    break
  fi
  if [ "$i" = 90 ]; then
    echo "error: backend did not start (see $BACKEND_LOG)" >&2
    tail -20 "$BACKEND_LOG" >&2 || true
    exit 1
  fi
  sleep 1
done

echo "> starting frontend (vite on :5173)"
(
  cd "$REPO_ROOT/frontend"
  nohup pnpm dev --host 127.0.0.1 --port 5173 >"$FRONTEND_LOG" 2>&1 &
  echo $! >"$FRONTEND_PID"
)
for i in $(seq 1 90); do
  if curl -sf http://127.0.0.1:5173 >/dev/null 2>&1; then
    echo "  frontend up"
    break
  fi
  if [ "$i" = 90 ]; then
    echo "error: frontend did not start (see $FRONTEND_LOG)" >&2
    tail -20 "$FRONTEND_LOG" >&2 || true
    exit 1
  fi
  sleep 1
done

echo
echo "midinero dev servers running:"
echo "  backend  http://127.0.0.1:8000/health"
echo "  frontend http://127.0.0.1:5173"
echo "logs: $PID_DIR"
echo "stop: scripts/dev-down.sh (or: make dev-down)"
