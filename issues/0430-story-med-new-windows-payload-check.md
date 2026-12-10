# 0430 — Check the Windows runtime payload

**Found:** #0429's comparison of the native desktop jobs.
**Affects:** `scripts/check_payload.py`, `scripts/run-payload-check.sh`,
`.github/workflows/ci.yml` (`windows-desktop`)
**Depends on:** #0429

## What happens

`check_payload.py` proves the payload runs without the machine it was built on.
It checks the Alembic head, the agent imports, FTS5, a served request,
read-only operation and the sandbox. It hard-codes `runtime/bin/python3`, so it cannot
run against a Windows payload, and the Windows job never runs it. Two other
parts are POSIX-only:

- every payload child gets `BARE_PATH = "/usr/bin:/bin"` as its `PATH`;
- the read-only check makes the payload read-only with `chmod -R a-w` and
  restores it with `chmod -R u+w`.

The runner around it, `run-payload-check.sh`, is a bash script, and the Windows
job has no bash step today; its steps use `pwsh`.

`build_payload.py` already knows the Windows layout: `python.exe` at the
runtime root, `java.exe`, `codex.exe`, and the zoneinfo fallback.

## What would close this

- `check_payload.py` finds every executable it runs through the same layout
  rules `build_payload.py` uses, on macOS, Linux and Windows.
- On Windows the payload children get a bare `PATH` of the system's own
  binaries (System32, as `MIDINERO_BUNDLE_BARE_PATH` in
  `scripts/run-windows-bundle-check.mjs` does), with no `java`, `uv` or Python.
- On Windows the read-only check makes the payload read-only with the
  platform's mechanism (the read-only attribute or an ACL) and restores it
  afterwards.
- The Windows job runs it against the built payload and fails on any check that
  fails, before the bundle is made. Its runner is Node or `pwsh`, not bash, and
  still invokes the checker with `uv run --project backend --frozen python`
  (see [`docs/linting.md`](../docs/linting.md)).
