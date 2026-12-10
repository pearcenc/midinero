import { guardApiContext } from './api-target'
import type { APIRequestContext } from '@playwright/test'
import { expect, test as base } from '@playwright/test'

/**
 * Shared Playwright `test` + `expect` for the e2e suite, with one rule baked in:
 *
 *   EVERY test starts from a clean database.
 *
 * Each run gets a disposable SQLite database from scripts/run_tests.py.
 * An auto fixture clears its tables before each test via the gated
 * `/test-support/clear-db` endpoint, preserving the schema. See docs/database.md.
 *
 * Specs must `import { expect, test } from './test'` (never `@playwright/test`
 * directly) so the auto-clean applies to them.
 */

const CLEAR_DB_URL = `${process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000'}/test-support/clear-db`
const API = process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000'

async function clearDatabase(request: APIRequestContext): Promise<void> {
  const resp = await request.post(CLEAR_DB_URL)
  if (!resp.ok()) {
    throw new Error(
      `clear-db failed: ${resp.status()} — is the backend running in MIDINERO_TEST_MODE?`,
    )
  }
}

export async function applicationToday(request: APIRequestContext): Promise<string> {
  const response = await request.get(`${API}/api/settings/application`)
  if (!response.ok()) throw new Error(`settings read failed: ${response.status()}`)
  const body = (await response.json()) as {
    settings: Array<{ name: string; value: unknown }>
  }
  const timezone = body.settings.find(
    (setting) => setting.name === 'local_timezone',
  )?.value
  if (typeof timezone !== 'string') throw new Error('local_timezone setting is missing')
  return new Intl.DateTimeFormat('en-CA', { timeZone: timezone }).format(new Date())
}

export const test = base.extend<{ autoCleanDb: void; autoWorkflowHelp: boolean }>({
  autoWorkflowHelp: [false, { option: true }],
  request: async ({ request, baseURL }, use) => {
    guardApiContext(
      request,
      baseURL!,
      process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000',
    )
    await use(request)
  },
  context: async ({ context, baseURL }, use) => {
    guardApiContext(
      context.request,
      baseURL!,
      process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000',
    )
    await use(context)
  },
  autoCleanDb: [
    async ({ request, autoWorkflowHelp }, use) => {
      await clearDatabase(request)
      const timezone = await request.patch(`${API}/api/settings/application`, {
        data: { local_timezone: 'UTC' },
      })
      if (!timezone.ok()) {
        throw new Error(`timezone setup failed: ${timezone.status()}`)
      }
      if (!autoWorkflowHelp) {
        for (const topic of ['bills', 'forecast', 'skip']) {
          const response = await request.post(
            `${API}/api/settings/help/${topic}/dismiss`,
          )
          if (!response.ok())
            throw new Error('Could not dismiss workflow help for this scenario')
        }
      }
      await use()
    },
    { auto: true },
  ],
})

export { expect }
