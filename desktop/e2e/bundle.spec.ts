import { desktopRequest } from './local-api'
import { pointOfColor } from './chart-pixels'
/**
 * The built bundle, copied somewhere else and launched from there (#0314).
 *
 * Moving it is the actual test. What breaks a bundle is an absolute path baked
 * in at build time — a venv whose scripts hard-code their interpreter, a `jlink`
 * image that resolved its own location, a `sys.path` entry into the checkout —
 * and every one of those produces something that launches perfectly where it
 * was built and nowhere else.
 *
 * The bundle check copies the bundle to a temporary directory and points this
 * at the copy. Without that,
 * `MIDINERO_BUNDLE` is unset and the whole file skips.
 */
import { existsSync } from 'node:fs'
import { dirname, join } from 'node:path'

import { _electron as electron, expect, test } from '@playwright/test'

import type { ElectronApplication, Page } from '@playwright/test'

/** Two transactions, the same fixture the frontend's own import suite uses. */
const FIXTURE = 'backend/tests/fixtures/bank_verbose.qfx'

const BUNDLE = process.env.MIDINERO_BUNDLE ?? ''
const APP_DIR = process.env.MIDINERO_APP_DIR ?? ''
const DATABASE = process.env.MIDINERO_DESKTOP_TEST_DB ?? ''

test.skip(!BUNDLE, 'no copied bundle; run `make desktop-check`')
test.describe.configure({ mode: 'serial' })

async function launch(): Promise<{ app: ElectronApplication; page: Page }> {
  const app = await electron.launch({
    executablePath: BUNDLE,
    env: {
      ...(process.env as Record<string, string>),
      ...(process.env.MIDINERO_BUNDLE_BARE_PATH
        ? { PATH: process.env.MIDINERO_BUNDLE_BARE_PATH }
        : {}),
    },
  })
  const page = await app.firstWindow({ timeout: 120_000 })
  await page.waitForLoadState('domcontentloaded')
  return { app, page }
}

async function listeningOn(port: string): Promise<boolean> {
  try {
    return (
      (
        await fetch(`http://127.0.0.1:${port}/health`, {
          signal: AbortSignal.timeout(1000),
        })
      ).status !== 0
    )
  } catch {
    return false
  }
}

test('a first launch from the copy creates its data and serves', async () => {
  const mac = process.platform === 'darwin'
  const bundleDirectory = dirname(BUNDLE)
  const resources = mac
    ? join(bundleDirectory, '..', 'Resources')
    : join(bundleDirectory, 'resources')
  for (const name of [
    'midinero-LICENSE',
    'THIRD-PARTY.txt',
    'codex/LICENSE',
    'codex/NOTICE',
    'codex/Ratatui-LICENSE',
    'pyodide/LICENSE',
    'pyodide/CPython-LICENSE',
  ]) {
    expect(existsSync(join(resources, 'licenses', name)), name).toBe(true)
  }
  for (const name of ['LICENSE', 'LICENSES.chromium.html']) {
    const notice = mac
      ? join(resources, 'licenses', `electron-${name}`)
      : join(bundleDirectory, name)
    expect(existsSync(notice), name).toBe(true)
  }

  // Nothing exists yet: this is the launch that migrates, which is also the
  // slowest there will ever be.
  expect(DATABASE).toMatch(/\.test\.db$/)
  expect(existsSync(DATABASE)).toBe(false)
  const { app, page } = await launch()
  const port = new URL(page.url()).port
  try {
    expect(existsSync(APP_DIR)).toBe(true)
    expect(existsSync(DATABASE)).toBe(true)

    // No system Python, no `uv`, no Java: the bundle carries all of it.
    const health = await desktopRequest(
      page,
      'GET',
      `${new URL(page.url()).origin}/health`,
    )
    expect((await health.json()).db_ok).toBe(true)

    // Every view the sidebar reaches, from the copy.
    for (const path of [
      '/accounts',
      '/bills',
      '/forecast',
      '/ledger/search',
      '/chat-history',
      '/settings',
    ]) {
      await page.goto(`${new URL(page.url()).origin}${path}`)
      await expect(
        page.locator('.mn-title-bar').first().getByTestId('identity-name'),
      ).toHaveText('Anon Admin')
    }

    // Write something, so the relaunch below has something to find.
    await page.goto(`${new URL(page.url()).origin}/accounts`)
    await page.getByTestId('account-name').fill('Copied Checking')
    await page.getByTestId('account-kind').selectOption('checking')
    await page.getByTestId('create-account').click()
    await expect(
      page.locator('.account-row', { hasText: 'Copied Checking' }),
    ).toHaveCount(1)
  } finally {
    if (process.platform === 'win32') {
      // A second quit request must wait for the same backend shutdown.
      await app.evaluate(({ app }) => {
        app.once('before-quit', () => setImmediate(() => app.quit()))
      })
    }
    await app.close()
  }

  // Quitting leaves no backend and no stale WAL — from the bundle too, where
  // the child is a bundled interpreter rather than a checkout's venv.
  await expect.poll(() => listeningOn(port), { timeout: 20_000 }).toBe(false)
  for (const sidecar of ['-wal', '-shm']) {
    await expect
      .poll(() => existsSync(`${DATABASE}${sidecar}`), {
        message: `SQLite should remove ${sidecar} on shutdown`,
        timeout: 20_000,
      })
      .toBe(false)
  }
})

test('a QFX statement imports into the copy and lands entries', async () => {
  const { app, page } = await launch()
  const origin = new URL(page.url()).origin
  try {
    await page.goto(`${origin}/import`)
    await page
      .getByTestId('file-input')
      .setInputFiles(join(import.meta.dirname, '..', '..', FIXTURE))
    await page.getByTestId('parse-button').click()
    await expect(page.getByTestId('preview')).toBeVisible()

    await page.getByTestId('target-account').selectOption({ label: 'Copied Checking' })
    const commitResponse = page
      .waitForResponse(
        (response) =>
          new URL(response.url()).pathname === '/api/import' &&
          response.request().method() === 'POST',
        { timeout: 20_000 },
      )
      .catch(() => null)
    await page.getByTestId('commit-button').click()
    const response = await commitResponse

    // Committing routes to the account's ledger, where the imported rows are.
    try {
      await expect(page).toHaveURL(/\/accounts\/\d+$/)
    } catch (error) {
      const errorNode = page.getByTestId('import-error')
      const message = (await errorNode.isVisible())
        ? await errorNode.textContent()
        : null
      throw new Error(
        `QFX commit stayed on ${page.url()} (HTTP ${response?.status() ?? 'no request'}; UI error: ${message ?? 'none'})`,
        { cause: error },
      )
    }
    await expect(page.locator('.lv-row')).toHaveCount(2)
  } finally {
    await app.close()
  }
})

test('relaunching opens the same data', async () => {
  const { app, page } = await launch()
  try {
    await expect(
      page.locator('.account-row', { hasText: 'Copied Checking' }),
    ).toHaveCount(1)
  } finally {
    await app.close()
  }
})

test('the copied package retains label Budget and Budget Only workflows at narrow width', async () => {
  const { app, page } = await launch()
  try {
    const origin = new URL(page.url()).origin
    const account = await (
      await desktopRequest(page, 'POST', `${origin}/api/accounts`, {
        data: { name: 'Synthetic copied allowance', kind: 'checking' },
      })
    ).json()
    const payee = await (
      await desktopRequest(page, 'POST', `${origin}/api/payees`, {
        data: { name: 'Synthetic copied household' },
      })
    ).json()
    const label = await (
      await desktopRequest(page, 'POST', `${origin}/api/labels`, {
        data: { name: 'Copied household', color: '#0a9396' },
      })
    ).json()
    const today = (
      await (await desktopRequest(page, 'GET', `${origin}/api/budget`)).json()
    ).as_of as string
    const past = new Date(`${today}T12:00:00Z`)
    past.setUTCMonth(past.getUTCMonth() - 2)
    const created = await desktopRequest(page, 'POST', `${origin}/api/recurring`, {
      data: {
        kind: 'bill',
        budget_only: false,
        payee_id: payee.id,
        account_id: account.id,
        amount: '100.00',
        frequency: 'monthly',
        next_date: past.toISOString().slice(0, 10),
        remaining_count: 6,
        label_id: label.id,
      },
    })
    expect(created.ok()).toBe(true)
    const item = await created.json()
    for (const [kind, amount, merchant] of [
      ['withdrawal', '18.00', 'Synthetic copied purchase'],
      ['deposit', '7.00', 'Synthetic copied refund'],
    ]) {
      expect(
        (
          await desktopRequest(
            page,
            'POST',
            `${origin}/api/accounts/${account.id}/ledger`,
            {
              data: { date: today, kind, amount, payee: merchant, label_id: label.id },
            },
          )
        ).ok(),
      ).toBe(true)
    }
    await page.setViewportSize({ width: 560, height: 850 })
    await page.getByTestId('nav-bills').click()
    await page.getByTestId('help-close-bills').click()
    const row = page
      .getByTestId('bills-row')
      .filter({ hasText: 'Synthetic copied household' })
    await row.getByTestId('edit-row').click()
    await page.getByTestId('edit-series').click()
    await page.getByTestId('budget-only-checkbox').check()
    await expect(page.getByTestId('budget-only-warning')).toBeVisible()
    await page.getByTestId('save').click()
    await expect(page.getByTestId('recurring-dialog')).toBeHidden()
    await expect(row.getByTestId('row-type')).toHaveText('Budget Only')
    await expect(row.getByTestId('enter-row')).toHaveCount(0)
    await expect(row.getByTestId('due')).not.toContainText('overdue')
    const saved = await (
      await desktopRequest(page, 'GET', `${origin}/api/recurring/${item.id}`)
    ).json()
    expect(saved.budget_only).toBe(true)
    expect(saved.due_date >= today).toBe(true)
    expect(
      (
        await (
          await desktopRequest(page, 'GET', `${origin}/api/accounts/${account.id}`)
        ).json()
      ).current_balance,
    ).toBe('-11.00')
    await page.getByTestId('nav-budget').click()
    await expect(page.getByTestId('budget-range-90_days')).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    const canvas = page.getByTestId('budget-chart').locator('canvas')
    await expect(canvas).toHaveCount(1)
    await canvas.click({ position: await pointOfColor(canvas, '#0a9396') })
    await expect(page.getByTestId('budget-search-scope')).toContainText(
      'Copied household',
    )
    await expect(page.getByTestId('results')).toContainText('Synthetic copied purchase')
    await expect(page.getByTestId('results')).not.toContainText(
      'Synthetic copied refund',
    )
  } finally {
    await app.close()
  }
})
