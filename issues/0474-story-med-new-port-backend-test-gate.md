# 0474 — Run the backend test gate from macOS and Windows

**Found:** the backend gate uses a Bash runner and parses a text coverage table.
**Affects:** `scripts/run-backend-tests.sh`, `scripts/disposable_db.py`,
`backend/tests/`, `Makefile`, and [the shared test gate](0478-feature-med-new-native-test-runners.md).
**Depends on:** #0478

## What happens

A native Windows checkout needs a portable way to run migrations, pytest and
coverage together. Put the shared disposable workspace and process handling
where the browser runner can reuse them.

## What would close this

- A single native command runs migrations and pytest with locked dependencies
  on both hosts. The existing Make target delegates to it.
- Each run validates isolated database and settings filenames before use.
  Parallel invocations use separate files and clean them up on success, failure
  and interruption.
- Machine-readable coverage results enforce the existing overall and
  derivation thresholds, and any failed check makes the command fail.
- The same shared cases run on both platforms. Tests that exercise OS-specific
  behavior have a named platform condition and reason.
