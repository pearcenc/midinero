#!/usr/bin/env bash
# Stop the midinero dev servers by freeing ports 8000 and 5173 and clearing any
# recorded pids. Start them again with scripts/dev.sh (or make dev).
set -euo pipefail
cd "$(dirname "$0")/.." # repo root

PID_DIR="${MIDINERO_PID_DIR:-/tmp/midinero-dev}"

echo "> stopping midinero dev servers"
for port in 8000 5173; do
  found=$(lsof -ti ":$port" 2>/dev/null) || true
  if [ -n "$found" ]; then
    echo "  freeing port $port"
    echo "$found" | xargs kill 2>/dev/null || true
  fi
done

# Best-effort cleanup of recorded pids (kill may already have run).
for pidfile in "$PID_DIR/backend.pid" "$PID_DIR/frontend.pid"; do
  if [ -f "$pidfile" ]; then
    kill "$(cat "$pidfile")" 2>/dev/null || true
    rm -f "$pidfile"
  fi
done

sleep 1
echo "> done"
