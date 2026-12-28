#!/usr/bin/env bash
# Build the application bundle if it is not there, copy it somewhere else, and
# launch it from the copy (#0314).
#
# Copying is the whole point: an absolute path baked in at build time produces a
# bundle that launches perfectly where it was built and nowhere else. This
# runner therefore never launches `desktop/dist/...` itself.
#
# The copy gets its own application directory and a disposable `*.test.db`
# (#0301/#0311), so a check never opens the file somebody uses — and because the
# directory does not exist yet, the first launch is the one that creates it.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

# macOS only: the `.app` layout below is the only one this check launches.
# Windows uses scripts/run-windows-bundle-check.mjs (README.md § The desktop app).
if [ "$(uname -s)" != "Darwin" ]; then
  echo "> bundle check: skipped (macOS only; see README.md § The desktop app)"
  exit 0
fi

BUNDLE_DIR="$REPO_ROOT/desktop/dist/midinero-darwin-arm64/midinero.app"
if [ ! -d "$BUNDLE_DIR" ]; then
  echo "> no bundle; building one"
  make desktop
fi

WORK="$(mktemp -d "${TMPDIR:-/tmp}/midinero-bundle-XXXXXX")"
cleanup() {
  rm -rf "$WORK"
}
trap cleanup EXIT

echo "> copying the bundle to $WORK"
cp -R "$BUNDLE_DIR" "$WORK/midinero.app"

APP_DIR="$WORK/data"
TEST_URL="sqlite+aiosqlite:///$APP_DIR/bundle.test.db"
python3 scripts/disposable_db.py "$TEST_URL"
TEST_SETTINGS="$APP_DIR/settings.test.json"
python3 scripts/disposable_db.py --settings "$TEST_SETTINGS"

echo "> launching the copy"
cd "$REPO_ROOT/desktop"
MIDINERO_BUNDLE="$WORK/midinero.app/Contents/MacOS/midinero" \
MIDINERO_APP_DIR="$APP_DIR" \
MIDINERO_DATABASE_URL="$TEST_URL" \
MIDINERO_SETTINGS_FILE="$TEST_SETTINGS" \
MIDINERO_DISPOSABLE_ONLY=1 \
MIDINERO_DESKTOP_TEST_DB="$APP_DIR/bundle.test.db" \
  pnpm test:e2e "$@" || {
    result=$?
    BACKEND_LOG="$APP_DIR/logs/backend.log"
    if [ -f "$BACKEND_LOG" ]; then
      echo "> copied-bundle backend log (last 300 lines)" >&2
      tail -n 300 "$BACKEND_LOG" >&2 || true
    fi
    echo "> available space for the copied bundle and its data" >&2
    df -h "$WORK" >&2 || true
    exit "$result"
  }
