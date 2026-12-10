import { defineConfig, devices } from '@playwright/test'

// The native test runner starts its own Vite and test-mode backend, then
// supplies their URLs. The defaults are for separately managed test servers.
export default defineConfig({
  testDir: './e2e',
  timeout: 30_000,
  fullyParallel: false,
  workers: 1,
  reporter: 'list',
  use: {
    baseURL: process.env.MIDINERO_E2E_BASE_URL ?? 'http://127.0.0.1:5173',
    // The app uses `data-test="..."` (Vue/Vitest convention), not data-testid.
    testIdAttribute: 'data-test',
    timezoneId: 'UTC',
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
})
