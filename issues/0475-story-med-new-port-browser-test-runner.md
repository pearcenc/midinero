# 0475 — Run browser E2E from macOS and Windows

**Found:** the browser runner uses `nohup`, `lsof`, and fixed development ports.
**Affects:** `scripts/run-e2e-tests.sh`, `frontend/playwright.config.ts`,
`frontend/vite.config.ts`, and [the shared test gate](0478-feature-med-new-native-test-runners.md).
**Depends on:** #0478, #0474

## What happens

Starting and stopping the browser test servers depends on a Unix shell. The
runner also stops other processes on the development ports before it starts.
Use the shared disposable workspace and the existing Playwright and Vite URL
overrides to run the suite alongside a developer's app.

## What would close this

- The runner starts its own backend and Vite on available loopback ports,
  waits for readiness, and runs the same Chromium suite on both hosts.
- Existing Playwright filters work. Startup and test failures return useful
  diagnostics and a nonzero exit code.
- Success, failure, and interruption stop only the runner's own processes
  and clean up its own test files. A developer's running app keeps its ports
  and database.
- The existing Make target delegates to the portable runner.
