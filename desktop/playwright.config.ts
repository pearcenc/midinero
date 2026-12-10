import { defineConfig } from '@playwright/test'

/**
 * The desktop shell's own suite (#0312), run by `scripts/run-desktop-tests.mjs`
 * (or `make desktop-test`).
 *
 * It launches the real application through Playwright's Electron driver rather
 * than mounting anything: the whole story is process ownership, and a mock of
 * the thing that owns the process proves nothing. The runner points it at a
 * disposable `*.test.db` and its own application directory, so the suite never
 * opens the file somebody uses (#0301).
 *
 * Serial, one worker: each test launches an application that binds a port and
 * takes the single-instance lock.
 */
export default defineConfig({
  testDir: './e2e',
  testMatch: process.env.MIDINERO_BUNDLE
    ? ['**/bundle.spec.ts', '**/report-*.spec.ts', '**/workflow-help.spec.ts']
    : undefined,
  timeout: 180_000,
  fullyParallel: false,
  workers: 1,
  reporter: 'list',
  // The app uses `data-test="..."`, the same convention as the frontend suite.
  use: { testIdAttribute: 'data-test' },
})
