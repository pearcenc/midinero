import { desktopRequest } from './local-api'
import { pointOfColor } from './chart-pixels'
/**
 * The shell itself, launched (#0312).
 *
 * Playwright's Electron driver starts the real application, which is the only
 * way to check the thing this story is about: a backend that is started, waited
 * for, and — the part that costs a write when it is wrong — ended.
 *
 * The runner (`scripts/run-desktop-tests.mjs`) supplies a disposable `*.test.db`
 * and its own application directory, so nothing here opens the file somebody
 * uses (#0301). The shell does not know it is under test: it passes a
 * caller's environment through, which is exactly the property
 * `lifecycle.spec.ts` pins.
 */
import { spawnSync } from 'node:child_process'
import { createServer } from 'node:net'
import { createRequire } from 'node:module'
import { existsSync, realpathSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'

import { _electron as electron, expect, test } from '@playwright/test'

import type { ElectronApplication, Page } from '@playwright/test'
import { choosePort } from '../src/lifecycle.js'

const DESKTOP_DIR = join(import.meta.dirname, '..')

/** The Electron binary, which the `electron` package exports as a path. */
const ELECTRON_BINARY = createRequire(import.meta.url)('electron') as string

/** The disposable database the runner created this run's shell against. */
function databaseFile(): string {
  const path = process.env.MIDINERO_DESKTOP_TEST_DB ?? ''
  expect(path, 'the runner must supply a disposable database').toMatch(/\.test\.db$/)
  return path
}

async function launch(
  environment: Record<string, string> = {},
): Promise<{ app: ElectronApplication; page: Page }> {
  const app = await electron.launch({
    args: ['.'],
    cwd: DESKTOP_DIR,
    env: { ...(process.env as Record<string, string>), ...environment },
  })
  const page = await app.firstWindow()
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

test('localhost token opt-out and fixed port persist without exposing a network interface', async () => {
  let { app, page } = await launch()
  try {
    let origin = new URL(page.url()).origin
    expect((await fetch(`${origin}/health`)).status).toBe(403)
    expect((await fetch(`${origin}/api/accounts`)).status).toBe(403)
    await page.goto(`${origin}/settings`)
    const toggle = page.getByTestId('setting-input-desktop_token_required')
    await expect(toggle).toBeChecked()
    await toggle.uncheck()
    await expect.poll(async () => (await fetch(`${origin}/health`)).status).toBe(200)

    const browserPage = app.waitForEvent('window')
    await app.evaluate(({ BrowserWindow }, url) => {
      const browser = new BrowserWindow({
        show: false,
        webPreferences: {
          nodeIntegration: false,
          contextIsolation: true,
          sandbox: true,
        },
      })
      void browser.loadURL(url)
    }, `${origin}/settings`)
    const browser = await browserPage
    for (const name of ['desktop_port', 'desktop_token_required']) {
      await expect(browser.getByTestId(`setting-input-${name}`)).toBeDisabled()
      await expect(browser.getByTestId(`setting-locked-${name}`)).toHaveText(
        'Available only in the Electron desktop app.',
      )
    }
    expect(
      (
        await fetch(`${origin}/api/settings/application`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ desktop_port: 8123 }),
        })
      ).status,
    ).toBe(403)
    await browser.close()

    const fixedPort = await choosePort(createServer)
    const input = page.getByTestId('setting-input-desktop_port')
    await input.fill(String(fixedPort))
    await input.blur()
    await expect
      .poll(async () => {
        const response = await desktopRequest(
          page,
          'GET',
          `${origin}/api/settings/application`,
        )
        return (await response.json()).settings.find(
          (setting: { name: string }) => setting.name === 'desktop_port',
        ).value
      })
      .toBe(fixedPort)
    await app.close()

    ;({ app, page } = await launch())
    origin = new URL(page.url()).origin
    expect(origin).toBe(`http://127.0.0.1:${fixedPort}`)
    expect((await fetch(`${origin}/health`)).status).toBe(200)
    await page.goto(`${origin}/settings`)
    await expect(
      page.getByTestId('setting-input-desktop_token_required'),
    ).not.toBeChecked()
    await page.getByTestId('setting-input-desktop_token_required').check()
    await expect.poll(async () => (await fetch(`${origin}/health`)).status).toBe(403)
    await expect(page.getByTestId('setting-input-desktop_port')).toHaveValue(
      String(fixedPort),
    )
  } finally {
    await desktopRequest(
      page,
      'PATCH',
      `${new URL(page.url()).origin}/api/settings/application`,
      {
        data: { desktop_token_required: true, desktop_port: 0 },
      },
    ).catch(() => {})
    await app.close()
  }
})

test('it starts a backend, waits for it, and opens one window on it', async () => {
  const { app, page } = await launch()
  try {
    const paths = await app.evaluate(({ app: electronApp }) => ({
      data: electronApp.getPath('userData'),
      logs: electronApp.getPath('logs'),
    }))
    expect(paths.data).toBe(process.env.MIDINERO_APP_DIR)
    expect(realpathSync(paths.logs)).toBe(realpathSync(join(paths.data, 'logs')))

    const origin = new URL(page.url()).origin
    // Loopback only, on a port chosen at launch rather than :8000 (#0307).
    expect(origin).toMatch(/^http:\/\/127\.0\.0\.1:\d+$/)
    expect(new URL(origin).port).not.toBe('8000')

    // The window was not shown before the backend answered: it is on the app.
    await expect(page.getByTestId('accounts-table')).toBeVisible()
    const health = await desktopRequest(page, 'GET', `${origin}/health`)
    expect(health.ok()).toBe(true)
    expect((await health.json()).db_ok).toBe(true)

    // Every view the sidebar reaches renders in the window, served by the
    // backend the shell started rather than by a dev server.
    for (const path of [
      '/bills',
      '/forecast',
      '/ledger/search',
      '/chat-history',
      '/settings',
      '/accounts',
    ]) {
      await page.goto(`${origin}${path}`)
      await expect(
        page.locator('.mn-title-bar').first().getByTestId('identity-name'),
      ).toHaveText('Anon Admin')
    }

    // One window, not two.
    expect(app.windows()).toHaveLength(1)
  } finally {
    await app.close()
  }
})

test('the renderer is a browser pointed at the app, with no bridge', async () => {
  const { app, page } = await launch()
  try {
    // Context isolation on and node integration off: nothing in the page asked
    // for an exception, because the app is served over HTTP like any site.
    const exposed = await page.evaluate(() => ({
      require: typeof (globalThis as Record<string, unknown>).require,
      process: typeof (globalThis as Record<string, unknown>).process,
    }))
    expect(exposed).toEqual({ require: 'undefined', process: 'undefined' })

    // A standard application menu, without which ⌘C/⌘V/⌘Q do nothing on macOS.
    const menu = await app.evaluate(({ Menu }) =>
      (Menu.getApplicationMenu()?.items ?? []).map((item) => item.role),
    )
    expect(menu).toEqual(expect.arrayContaining(['editmenu', 'windowmenu']))
  } finally {
    await app.close()
  }
})

test('a deep link survives a reload, because the app is served over HTTP', async () => {
  const { app, page } = await launch()
  try {
    await page.getByTestId('nav-settings').click()
    await expect(page).toHaveURL(/\/settings$/)
    // `createWebHistory()` means this arrives as a request for a path that is
    // not a file. `app/spa.py` is what answers it; `file://` could not.
    await page.reload()
    await expect(page.getByTestId('settings-tabs')).toBeVisible()
  } finally {
    await app.close()
  }
})

test('quitting leaves no backend and no stale WAL', async () => {
  const { app, page } = await launch()
  const port = new URL(page.url()).port
  const database = databaseFile()
  expect(await listeningOn(port)).toBe(true)

  await app.close()

  // The child is killed as a process group, so nothing it spawned outlives it.
  await expect.poll(() => listeningOn(port), { timeout: 15_000 }).toBe(false)
  // A clean SQLite shutdown checkpoints and removes its sidecars, so their
  // absence is the proof that the backend was *stopped* rather than orphaned or
  // killed mid-write. Polled rather than asserted once, because the socket is
  // released at the start of the shutdown and the pool is disposed at the end
  // of it — the port going quiet is not the process being gone.
  for (const sidecar of ['-wal', '-shm']) {
    await expect
      .poll(() => existsSync(`${database}${sidecar}`), { timeout: 15_000 })
      .toBe(false)
  }
  expect(existsSync(dirname(database))).toBe(true)
})

test('a backend that cannot start says so, and names its log', async () => {
  // A database URL whose directory cannot be created: migrations fail, which is
  // the first thing the shell does and the most likely thing to go wrong on a
  // first launch.
  const file = join(dirname(databaseFile()), 'not-a-directory')
  writeFileSync(file, '')
  const { app, page } = await launch({
    MIDINERO_DATABASE_URL: `sqlite+aiosqlite:///${join(file, 'x.test.db').replaceAll('\\', '/')}`,
  })
  try {
    await expect(page.getByTestId('failure-title')).toHaveText(
      'midinero could not start',
    )
    await expect(page.getByTestId('failure-reason')).toContainText(/migrations/)
    // The message a user can act on is the one that says where to look.
    await expect(page.getByTestId('failure-log-path')).toContainText('backend.log')
  } finally {
    await app.close()
  }
})

test('a second launch does not start a second backend', async () => {
  const { app, page } = await launch()
  const origin = new URL(page.url()).origin
  try {
    // Two shells on one SQLite file is one writer and one loser, so the second
    // process takes no lock, starts nothing and exits. That it also *focuses*
    // the first window is the one criterion in this story a machine cannot
    // check; it is recorded as operator-verified in the issue's Outcome.
    // Match Playwright's default Electron sandbox setting on the Linux runner (#0372).
    const second = spawnSync(ELECTRON_BINARY, ['--no-sandbox', '.'], {
      cwd: DESKTOP_DIR,
      timeout: 60_000,
      encoding: 'utf8',
    })
    expect(second.error).toBeUndefined()
    expect(
      second.status,
      `signal=${second.signal}\nstdout=${second.stdout}\nstderr=${second.stderr}`,
    ).toBe(0)
    // The first application is untouched: one window, still on its own backend.
    expect(app.windows()).toHaveLength(1)
    expect(new URL(page.url()).origin).toBe(origin)
    expect((await desktopRequest(page, 'GET', `${origin}/health`)).ok()).toBe(true)
  } finally {
    await app.close()
  }
})

test('Budget opens and drills into its exact ledger scope in Electron', async () => {
  const { app, page } = await launch()
  try {
    const origin = new URL(page.url()).origin
    const account = await (
      await desktopRequest(page, 'POST', `${origin}/api/accounts`, {
        data: { name: 'Synthetic desktop Budget', kind: 'checking' },
      })
    ).json()
    const label = await (
      await desktopRequest(page, 'POST', `${origin}/api/labels`, {
        data: { name: 'Desktop Budget label', color: '#0a9396' },
      })
    ).json()
    await desktopRequest(page, 'POST', `${origin}/api/accounts/${account.id}/ledger`, {
      data: {
        // The app's date basis is the machine's zone, not UTC.
        date: new Intl.DateTimeFormat('en-CA').format(new Date()),
        amount: '18.00',
        kind: 'withdrawal',
        payee: 'Synthetic desktop merchant',
        label_id: label.id,
      },
    })
    await page.getByTestId('nav-budget').click()
    await expect(page.getByTestId('budget-view')).toBeVisible()
    await expect(page.getByTestId('budget-range-90_days')).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    const canvas = page.getByTestId('budget-chart').locator('canvas')
    await expect(canvas).toHaveCount(1)
    await canvas.click({ position: await pointOfColor(canvas, '#0a9396') })
    await expect(page.getByTestId('results')).toContainText(
      'Synthetic desktop merchant',
    )
    await expect(page.getByTestId('budget-search-scope')).toContainText(
      'Desktop Budget label',
    )
  } finally {
    await app.close()
  }
})
