#!/usr/bin/env bash
# Build the desktop runtime payload if it is not there, then check it (#0313).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

PAYLOAD="${MIDINERO_PAYLOAD_DIR:-$REPO_ROOT/desktop/payload}"
if [ ! -f "$PAYLOAD/payload.json" ]; then
  echo "> no payload at $PAYLOAD; building it"
  uv run --project backend --frozen python scripts/build_payload.py --output "$PAYLOAD"
fi

uv run --project backend --frozen python scripts/check_payload.py --payload "$PAYLOAD"
