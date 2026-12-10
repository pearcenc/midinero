/// <reference lib="dom" />
/**
 * File › New…, Open… and Open Recent in the real shell (#0426).
 *
 * The native dialogs, message boxes and the trash are replaced in the main
 * process, so a test chooses the file and reads what would have been shown;
 * everything after that — the check, the stop and wait, the migration, the new
 * backend, the window — is the production path. Every database here is a
 * disposable `*.test.db` in this test's own directory (#0301), and the runner's
 * database is never written. Set `MIDINERO_BUNDLE` to drive a packaged app.
 */
import { spawn, spawnSync } from 'node:child_process'
import type { ChildProcess } from 'node:child_process'
import {
  existsSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  rmSync,
  writeFileSync,
} from 'node:fs'
import { createServer } from 'node:net'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'

import { _electron as electron, expect, test } from '@playwright/test'
import type { ElectronApplication, Page } from '@playwright/test'

import { choosePort } from '../src/lifecycle.js'
import { desktopRequest } from './local-api'

const DESKTOP_DIR = join(import.meta.dirname, '..')
const BACKEND_DIR = join(DESKTOP_DIR, '..', 'backend')
const PYTHON = join(
  BACKEND_DIR,
  '.venv',
  ...(process.platform === 'win32' ? ['Scripts', 'python.exe'] : ['bin', 'python']),
)
const APP_DIR = process.env.MIDINERO_APP_DIR ?? ''

type Shell = {
  busy: boolean
  file: string | null
  origin: string | null
  pid: number | null
}

let workspace = ''
test.beforeEach(() => {
  expect(APP_DIR, 'the runner must supply an application directory').not.toBe('')
  workspace = mkdtempSync(join(tmpdir(), 'midinero-switching-'))
})
test.afterEach(() => rmSync(workspace, { recursive: true, force: true }))

function file(name: string): string {
  expect(name).toMatch(/\.test\.db$/)
  return join(workspace, name)
}

async function launch(
  environment: Record<string, string> = {},
): Promise<{ app: ElectronApplication; page: Page }> {
  // `MIDINERO_BUNDLE` runs the same checks against a packaged app:
  // `./scripts/run-bundle-check.sh e2e/switching.spec.ts`.
  const app = await electron.launch({
    ...(process.env.MIDINERO_BUNDLE
      ? { executablePath: process.env.MIDINERO_BUNDLE, args: [] }
      : { args: ['.'] }),
    cwd: DESKTOP_DIR,
    env: {
      ...(process.env as Record<string, string>),
      MIDINERO_TEST_MODE: '1',
      ...environment,
    },
  })
  const page = await app.firstWindow()
  await page.waitForLoadState('domcontentloaded')
  await stubNativeUi(app)
  return { app, page }
}

/** What the stubbed trash was given, and whether the lock was held then. */
type Trashed = { path: string; files: string[]; locked: boolean }

/**
 * Dialogs answer with `nextPath`; message boxes and the trash are recorded.
 * The trash also asks another process whether the replaced file's lock is
 * free, which is the moment a racing backend would open it (#0447), and fails
 * while `trashFails` is set.
 */
async function stubNativeUi(app: ElectronApplication) {
  await app.evaluate(
    ({ dialog, shell }, { python, backendDir }) => {
      const fs = process.getBuiltinModule('node:fs')
      const { spawnSync } = process.getBuiltinModule('node:child_process')
      const g = globalThis as unknown as Record<string, unknown> & {
        dialogs: { kind: string; defaultPath: string }[]
        errors: string[]
        trashed: Trashed[]
        trashFails: boolean
        nextPath: string | null
      }
      g.dialogs = []
      g.errors = []
      g.trashed = []
      g.trashFails = false
      g.nextPath = null
      const last = (args: unknown[]) =>
        args[args.length - 1] as {
          defaultPath?: string
          message?: string
          detail?: string
        }
      dialog.showSaveDialog = (async (...args: unknown[]) => {
        g.dialogs.push({ kind: 'save', defaultPath: last(args).defaultPath ?? '' })
        return { canceled: g.nextPath === null, filePath: g.nextPath ?? '' }
      }) as typeof dialog.showSaveDialog
      dialog.showOpenDialog = (async (...args: unknown[]) => {
        g.dialogs.push({ kind: 'open', defaultPath: last(args).defaultPath ?? '' })
        return {
          canceled: g.nextPath === null,
          filePaths: g.nextPath ? [g.nextPath] : [],
        }
      }) as typeof dialog.showOpenDialog
      dialog.showMessageBox = (async (...args: unknown[]) => {
        const options = last(args)
        g.errors.push(`${options.message} ${options.detail}`)
        return { response: 0, checkboxChecked: false }
      }) as typeof dialog.showMessageBox
      shell.trashItem = async (path: string) => {
        const probe = spawnSync(
          python,
          [
            '-c',
            'import sys; from pathlib import Path; from app import dbfile; ' +
              'print(dbfile.in_use(Path(sys.argv[1])))',
            path.replace(/\.replaced-[^\\/]+$/, ''),
          ],
          { cwd: backendDir, encoding: 'utf8' },
        )
        g.trashed.push({
          path,
          files: fs.readdirSync(path).sort(),
          locked: probe.stdout.trim() === 'True',
        })
        if (g.trashFails) throw new Error('The trash is not available here.')
        fs.rmSync(path, { recursive: true })
      }
    },
    { python: PYTHON, backendDir: BACKEND_DIR },
  )
}

const shellState = (app: ElectronApplication) =>
  app.evaluate(() => (globalThis as unknown as { midineroShell: Shell }).midineroShell)

const recorded = (app: ElectronApplication) =>
  app.evaluate(() => {
    const g = globalThis as unknown as {
      dialogs: { kind: string; defaultPath: string }[]
      errors: string[]
      trashed: Trashed[]
    }
    return { dialogs: g.dialogs, errors: g.errors, trashed: g.trashed }
  })

/** Choose *path* in the next dialog and click a File menu item. */
async function choose(app: ElectronApplication, id: string, path: string | null) {
  await app.evaluate(
    ({ Menu }, { id, path }) => {
      ;(globalThis as unknown as { nextPath: string | null }).nextPath = path
      Menu.getApplicationMenu()?.getMenuItemById(id)?.click()
    },
    { id, path },
  )
}

/** Wait for the shell to be serving *path*, idle. */
async function servingFile(app: ElectronApplication, path: string) {
  await expect
    .poll(
      async () => {
        const state = await shellState(app)
        return state.busy ? null : state.file
      },
      { timeout: 60_000 },
    )
    .toBe(path)
}

/** Wait for one more recorded error, with the shell idle again. */
async function refused(app: ElectronApplication, before: number): Promise<string> {
  await expect
    .poll(
      async () => {
        const [state, seen] = [await shellState(app), await recorded(app)]
        return !state.busy && seen.errors.length > before
      },
      { timeout: 60_000 },
    )
    .toBe(true)
  const { errors } = await recorded(app)
  return errors[errors.length - 1]
}

async function accounts(page: Page, app: ElectronApplication): Promise<string[]> {
  const { origin } = await shellState(app)
  await expect.poll(() => page.url()).toContain(origin ?? 'none')
  const response = await desktopRequest(page, 'GET', `${origin}/api/accounts`)
  return ((await response.json()) as { name: string }[]).map((account) => account.name)
}

async function addAccount(page: Page, app: ElectronApplication, name: string) {
  const { origin } = await shellState(app)
  const response = await desktopRequest(page, 'POST', `${origin}/api/accounts`, {
    data: { name, kind: 'checking', opening_balance: '10.00' },
  })
  expect(response.ok()).toBe(true)
}

async function title(app: ElectronApplication) {
  return app.evaluate(({ BrowserWindow }) =>
    BrowserWindow.getAllWindows()[0]?.getTitle(),
  )
}

async function recentItems(app: ElectronApplication) {
  return app.evaluate(({ Menu }) =>
    (Menu.getApplicationMenu()?.getMenuItemById('file-recent')?.submenu?.items ?? [])
      .filter(
        (item) =>
          (item.id ?? '').startsWith('file-recent-') && item.id !== 'file-recent-clear',
      )
      .map((item) => ({ id: item.id, label: item.label, enabled: item.enabled })),
  )
}

function python(args: string[], database: string) {
  const result = spawnSync(PYTHON, args, {
    cwd: BACKEND_DIR,
    env: {
      ...process.env,
      MIDINERO_DATABASE_URL: `sqlite+aiosqlite:///${database.replaceAll('\\', '/')}`,
      MIDINERO_SETTINGS_FILE: join(workspace, 'fixture-settings.test.json'),
    },
    encoding: 'utf8',
  })
  expect(result.status, result.stderr).toBe(0)
}

function sqlite(database: string, sql: string) {
  python(
    [
      '-c',
      `import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); c.executescript(sys.argv[2]); c.commit(); c.close()`,
      database,
      sql,
    ],
    database,
  )
}

/** Another backend's lock on *database*, held until the returned process ends. */
async function holdLock(database: string): Promise<ChildProcess> {
  const holder = spawn(
    PYTHON,
    [
      '-c',
      'import sys, time; from pathlib import Path; from app import dbfile; ' +
        'held = dbfile.acquire(Path(sys.argv[1])); print("locked", flush=True); time.sleep(600)',
      database,
    ],
    { cwd: BACKEND_DIR, stdio: ['ignore', 'pipe', 'inherit'] },
  )
  await new Promise<void>((resolve) => holder.stdout?.once('data', () => resolve()))
  return holder
}

/** A real backend serving *database*, as `make dev` runs one. */
async function serveDatabase(database: string): Promise<ChildProcess> {
  const port = await choosePort(createServer)
  const server = spawn(PYTHON, ['-m', 'app.serve'], {
    cwd: BACKEND_DIR,
    env: {
      ...process.env,
      MIDINERO_DATABASE_URL: `sqlite+aiosqlite:///${database.replaceAll('\\', '/')}`,
      MIDINERO_SETTINGS_FILE: join(workspace, 'served-settings.test.json'),
      MIDINERO_HOST: '127.0.0.1',
      MIDINERO_PORT: String(port),
      MIDINERO_DESKTOP: '',
    },
    stdio: 'ignore',
  })
  await expect
    .poll(
      async () => {
        try {
          return (await fetch(`http://127.0.0.1:${port}/health`)).status
        } catch {
          return 0
        }
      },
      { timeout: 60_000 },
    )
    .toBe(200)
  return server
}

const escaped = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

const sidecars = (path: string) =>
  ['-wal', '-shm'].filter((suffix) => existsSync(`${path}${suffix}`))

test('new, open, recent and relaunch keep each file and its data', async () => {
  const b = file('b.test.db')
  const c = file('c.test.db')
  const timezone = 'Etc/UTC'
  let { app, page } = await launch({ TZ: timezone })
  try {
    await choose(app, 'file-new', b)
    await servingFile(app, b)
    expect(await accounts(page, app)).toEqual([])
    expect(await title(app)).toBe('b.test.db — midinero')
    const { origin } = await shellState(app)
    const zone = (
      await (
        await desktopRequest(page, 'GET', `${origin}/api/settings/application`)
      ).json()
    ).settings.find((s: { name: string }) => s.name === 'local_timezone').value
    expect(zone).toBe(timezone)
    await addAccount(page, app, 'Synthetic B')

    await choose(app, 'file-new', c)
    await servingFile(app, c)
    await addAccount(page, app, 'Synthetic C')
    // The file left behind was checkpointed and closed.
    expect(sidecars(b)).toEqual([])

    await choose(app, 'file-open', b)
    await servingFile(app, b)
    expect(await accounts(page, app)).toEqual(['Synthetic B'])
    expect(sidecars(c)).toEqual([])

    // Both dialogs start in the default directory every time.
    const { dialogs } = await recorded(app)
    expect(dialogs.map((d) => d.kind)).toEqual(['save', 'save', 'open'])
    for (const dialog of dialogs) {
      expect(dialog.defaultPath.startsWith(resolve(APP_DIR))).toBe(true)
    }

    const recent = await recentItems(app)
    expect(recent[0].label).toContain('b.test.db')
    expect(recent[1].label).toContain('c.test.db')
    await app.evaluate(
      ({ Menu }, id) => Menu.getApplicationMenu()?.getMenuItemById(id)?.click(),
      recent[1].id,
    )
    await servingFile(app, c)
    expect(await accounts(page, app)).toEqual(['Synthetic C'])
    await page.reload()
    expect(await title(app)).toBe('c.test.db — midinero')
    await app.close()

    // Relaunching opens the last file used.
    ;({ app, page } = await launch({ MIDINERO_DATABASE_URL: '' }))
    await servingFile(app, c)
    expect(await accounts(page, app)).toEqual(['Synthetic C'])
    await choose(app, 'file-open', b)
    await servingFile(app, b)
    await app.close()

    // A recent file that is gone is shown as missing and cannot be opened.
    rmSync(c)
    ;({ app, page } = await launch({ MIDINERO_DATABASE_URL: '' }))
    await servingFile(app, b)
    const missing = (await recentItems(app)).find((item) =>
      item.label.includes('c.test.db'),
    )
    expect(missing?.label).toContain('(missing)')
    expect(missing?.enabled).toBe(false)
  } finally {
    await app.close()
  }
})

test('each file keeps its own grid layouts across a switch and a relaunch', async () => {
  const b = file('layout-b.test.db')
  const c = file('layout-c.test.db')
  const headers = (page: Page) => page.locator('.aheader [data-column]')
  const showAccounts = async (page: Page, app: ElectronApplication) => {
    const { origin } = await shellState(app)
    await expect.poll(() => page.url()).toContain(origin ?? 'none')
    await page.getByTestId('nav-accounts').click()
  }
  let { app, page } = await launch()
  try {
    await choose(app, 'file-new', b)
    await servingFile(app, b)
    const { origin } = await shellState(app)
    const saved = await desktopRequest(
      page,
      'PUT',
      `${origin}/api/settings/grid-layouts/accounts`,
      { data: { order: ['balance', 'name'], hidden: ['kind'] } },
    )
    expect(saved.ok()).toBe(true)
    await page.reload()
    await showAccounts(page, app)
    await expect(headers(page).first()).toHaveText('Balance')
    await expect(headers(page)).not.toContainText(['Type'])

    // Another file has its own (default) layouts.
    await choose(app, 'file-new', c)
    await servingFile(app, c)
    await showAccounts(page, app)
    await expect(headers(page).first()).toHaveText('Name')
    await expect(headers(page).nth(1)).toHaveText('Type')

    // Switching back restores the first file's layouts.
    await choose(app, 'file-open', b)
    await servingFile(app, b)
    await showAccounts(page, app)
    await expect(headers(page).first()).toHaveText('Balance')
    await app.close()

    // So does a relaunch, which opens the last file used.
    ;({ app, page } = await launch({ MIDINERO_DATABASE_URL: '' }))
    await servingFile(app, b)
    await showAccounts(page, app)
    await expect(headers(page).first()).toHaveText('Balance')
    await expect(headers(page)).not.toContainText(['Type'])
  } finally {
    await app.close()
  }
})

test('replace moves the old file and its sidecars to the trash first', async () => {
  const d = file('d.test.db')
  const e = file('e.test.db')
  writeFileSync(d, 'an old file')
  writeFileSync(`${d}-wal`, 'an old journal')
  python(['-m', 'app.migrate'], e)
  const { app, page } = await launch()
  let holder: ChildProcess | null = null
  try {
    await choose(app, 'file-new', d)
    await servingFile(app, d)
    // One folder holding the file and its WAL, trashed with the lock held.
    const trashed = (await recorded(app)).trashed
    expect(trashed).toEqual([
      {
        path: expect.stringMatching(new RegExp(`^${escaped(d)}\\.replaced-`)),
        files: ['d.test.db', 'd.test.db-wal'],
        locked: true,
      },
    ])
    expect(existsSync(trashed[0].path)).toBe(false)
    expect(await accounts(page, app)).toEqual([])

    // The open file cannot be replaced.
    let errors = (await recorded(app)).errors.length
    await choose(app, 'file-new', d)
    expect(await refused(app, errors)).toContain('is open now')
    expect((await shellState(app)).file).toBe(d)

    // Nor can one another copy of midinero has open.
    holder = await holdLock(e)
    const before = readFileSync(e)
    errors = (await recorded(app)).errors.length
    await choose(app, 'file-new', e)
    expect(await refused(app, errors)).toContain('another copy of midinero')
    expect(readFileSync(e).equals(before)).toBe(true)
    expect((await recorded(app)).trashed).toEqual(trashed)
    expect((await shellState(app)).file).toBe(d)
  } finally {
    holder?.kill()
    await app.close()
  }
})

test('a replace the trash refuses puts every file back, unlocked', async () => {
  const start = file('start.test.db')
  const d = file('d.test.db')
  writeFileSync(d, 'an old file')
  writeFileSync(`${d}-wal`, 'an old journal')
  writeFileSync(`${d}-shm`, 'an old index')
  const { app } = await launch()
  try {
    await choose(app, 'file-new', start)
    await servingFile(app, start)
    await app.evaluate(() => {
      ;(globalThis as unknown as { trashFails: boolean }).trashFails = true
    })
    const errors = (await recorded(app)).errors.length
    await choose(app, 'file-new', d)
    expect(await refused(app, errors)).toContain('The trash is not available here.')
    expect((await shellState(app)).file).toBe(start)
    expect(readFileSync(d, 'utf8')).toBe('an old file')
    expect(readFileSync(`${d}-wal`, 'utf8')).toBe('an old journal')
    expect(readFileSync(`${d}-shm`, 'utf8')).toBe('an old index')
    expect(
      readdirSync(workspace).filter((name) => name.includes('.replaced-')),
    ).toEqual([])
    // The holder released the lock when it was done.
    python(
      [
        '-c',
        'import sys; from pathlib import Path; from app import dbfile; ' +
          'assert not dbfile.in_use(Path(sys.argv[1]))',
        d,
      ],
      d,
    )
  } finally {
    await app.close()
  }
})

test('refused files leave the previous file open and the chosen file unchanged', async () => {
  const start = file('start.test.db')
  const text = file('text.test.db')
  const other = file('other.test.db')
  const newer = file('newer.test.db')
  const locked = file('locked.test.db')
  const served = file('served.test.db')
  writeFileSync(text, 'not a database\n')
  sqlite(other, 'CREATE TABLE things (id INTEGER PRIMARY KEY);')
  python(['-m', 'app.migrate'], newer)
  sqlite(newer, "UPDATE alembic_version SET version_num = '9999_from_later';")
  python(['-m', 'app.migrate'], locked)
  python(['-m', 'app.migrate'], served)
  const holder = await holdLock(locked)
  const server = await serveDatabase(served)
  const { app } = await launch()
  try {
    await choose(app, 'file-new', start)
    await servingFile(app, start)
    for (const [path, expected] of [
      [text, 'not a midinero database'],
      [other, 'not a midinero database'],
      [newer, 'newer version of midinero'],
      [locked, 'another copy of midinero'],
      [served, 'another copy of midinero'],
    ]) {
      const before = readFileSync(path)
      const neighbours = sidecars(path)
      const errors = (await recorded(app)).errors.length
      await choose(app, 'file-open', path)
      expect(await refused(app, errors)).toContain(expected)
      expect((await shellState(app)).file).toBe(start)
      expect(readFileSync(path).equals(before)).toBe(true)
      expect(sidecars(path)).toEqual(neighbours)
    }
  } finally {
    holder.kill()
    server.kill()
    await app.close()
  }
})

test('after a switch the sandbox works on the new file and a crash is reported', async () => {
  const fresh = file('fresh.test.db')
  const { app, page } = await launch()
  try {
    await choose(app, 'file-new', fresh)
    await servingFile(app, fresh)
    const { origin, pid } = await shellState(app)
    const response = await desktopRequest(
      page,
      'POST',
      `${origin}/test-support/sandbox-run`,
      {
        data: { code: 'print(6 * 7)', timeout_seconds: 60 },
      },
    )
    const body = (await response.json()) as { stdout: string; exit_code: number }
    expect(response.ok(), JSON.stringify(body)).toBe(true)
    expect(body.stdout.trim()).toBe('42')

    process.kill(process.platform === 'win32' ? Number(pid) : -Number(pid), 'SIGKILL')
    await expect(page.getByTestId('failure-title')).toHaveText('midinero stopped')
  } finally {
    await app.close()
  }
})

test('an old database opened from the menu does not seed the settings file', async () => {
  const old = file('old.test.db')
  const settings = process.env.MIDINERO_SETTINGS_FILE ?? ''
  expect(settings).toMatch(/\.test\.json$/)
  python(['-m', 'alembic', 'upgrade', '0026_import_fingerprint'], old)
  sqlite(
    old,
    "UPDATE application_settings SET chat_model = 'from-the-old-file', desktop_token_required = 0;",
  )
  const { app, page } = await launch()
  try {
    // Nothing may recreate the file before the switch migrates the old one.
    await page.goto('about:blank')
    rmSync(settings, { force: true })
    await choose(app, 'file-open', old)
    await servingFile(app, old)
    const stored = JSON.parse(readFileSync(settings, 'utf8'))
    expect(stored.chat_model).toBe('')
    expect(stored.desktop_token_required).toBe(true)
    expect(await accounts(page, app)).toEqual([])
  } finally {
    await app.close()
  }
})
