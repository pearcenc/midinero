/// <reference lib="dom" />
/**
 * File › Back Up… and File › Restore from Backup… in the real shell (#0452).
 *
 * As in `switching.spec.ts`, the native dialogs, message boxes and the trash
 * are replaced in the main process; the copy, the checks, the stop, the
 * migration and the new backend are the production path. Every database here
 * is a disposable `*.test.db`, and the runner sets `MIDINERO_DISPOSABLE_ONLY`
 * so `app.backup` refuses any other name (#0301).
 */
import { spawnSync } from 'node:child_process'
import type { ChildProcess } from 'node:child_process'
import { spawn } from 'node:child_process'
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  realpathSync,
  rmSync,
  statSync,
  writeFileSync,
} from 'node:fs'
import { tmpdir } from 'node:os'
import { basename, dirname, join } from 'node:path'

import { _electron as electron, expect, test } from '@playwright/test'
import type { ElectronApplication, Page } from '@playwright/test'

import { backupSubfolder } from '../src/files.js'
import { desktopRequest } from './local-api'

const DESKTOP_DIR = join(import.meta.dirname, '..')
const BACKEND_DIR = join(DESKTOP_DIR, '..', 'backend')
const PYTHON = join(
  BACKEND_DIR,
  '.venv',
  ...(process.platform === 'win32' ? ['Scripts', 'python.exe'] : ['bin', 'python']),
)
const APP_DIR = process.env.MIDINERO_APP_DIR ?? ''

type Shell = { busy: boolean; file: string | null; origin: string | null }
type Box = { type: string; message: string; detail: string }

let workspace = ''
test.beforeEach(() => {
  expect(APP_DIR, 'the runner must supply an application directory').not.toBe('')
  expect(process.env.MIDINERO_DISPOSABLE_ONLY).toBe('1')
  workspace = realpathSync(mkdtempSync(join(tmpdir(), 'midinero-backup-')))
})
test.afterEach(() => {
  rmSync(workspace, { recursive: true, force: true })
  rmSync(join(APP_DIR, 'backups'), { recursive: true, force: true })
})

function file(name: string): string {
  expect(name).toMatch(/\.test\.db$/)
  return join(workspace, name)
}

async function launch(): Promise<{ app: ElectronApplication; page: Page }> {
  const app = await electron.launch({
    args: ['.'],
    cwd: DESKTOP_DIR,
    env: { ...(process.env as Record<string, string>), MIDINERO_TEST_MODE: '1' },
  })
  const page = await app.firstWindow()
  await page.waitForLoadState('domcontentloaded')
  await app.evaluate(({ dialog, shell }) => {
    const fs = process.getBuiltinModule('node:fs')
    const g = globalThis as unknown as Record<string, unknown> & {
      dialogs: { kind: string; defaultPath: string }[]
      boxes: Box[]
      trashed: { path: string; files: string[] }[]
      nextPath: string | null
      nextResponse: number
    }
    g.dialogs = []
    g.boxes = []
    g.trashed = []
    g.nextPath = null
    g.nextResponse = 0
    const last = (args: unknown[]) =>
      args[args.length - 1] as Partial<Box> & { defaultPath?: string }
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
      g.boxes.push({
        type: options.type ?? '',
        message: options.message ?? '',
        detail: options.detail ?? '',
      })
      return { response: g.nextResponse, checkboxChecked: false }
    }) as typeof dialog.showMessageBox
    shell.trashItem = async (path: string) => {
      g.trashed.push({ path, files: fs.readdirSync(path).sort() })
      fs.rmSync(path, { recursive: true })
    }
  })
  return { app, page }
}

const shellState = (app: ElectronApplication) =>
  app.evaluate(() => (globalThis as unknown as { midineroShell: Shell }).midineroShell)

const recorded = (app: ElectronApplication) =>
  app.evaluate(() => {
    const g = globalThis as unknown as {
      dialogs: { kind: string; defaultPath: string }[]
      boxes: Box[]
      trashed: { path: string; files: string[] }[]
    }
    return { dialogs: g.dialogs, boxes: g.boxes, trashed: g.trashed }
  })

async function choose(
  app: ElectronApplication,
  id: string,
  path: string | null,
  response = 0,
) {
  await app.evaluate(
    ({ Menu }, { id, path, response }) => {
      const g = globalThis as unknown as {
        nextPath: string | null
        nextResponse: number
      }
      g.nextPath = path
      g.nextResponse = response
      Menu.getApplicationMenu()?.getMenuItemById(id)?.click()
    },
    { id, path, response },
  )
}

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

/** Wait for *count* more message boxes with the shell idle; the last one. */
async function nextBox(
  app: ElectronApplication,
  before: number,
  count = 1,
): Promise<Box> {
  await expect
    .poll(
      async () => {
        const [state, seen] = [await shellState(app), await recorded(app)]
        return !state.busy && seen.boxes.length >= before + count
      },
      { timeout: 90_000 },
    )
    .toBe(true)
  const { boxes } = await recorded(app)
  return boxes[boxes.length - 1]
}

const boxCount = async (app: ElectronApplication) => (await recorded(app)).boxes.length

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

function python(args: string[], database: string) {
  const result = spawnSync(PYTHON, args, {
    cwd: BACKEND_DIR,
    env: {
      ...process.env,
      MIDINERO_DATABASE_URL: `sqlite+aiosqlite:///${database.replaceAll('\\', '/')}`,
      MIDINERO_SETTINGS_FILE: join(workspace, 'fixture-settings.test.json'),
      MIDINERO_BACKUP_DIR: '',
    },
    encoding: 'utf8',
  })
  expect(result.status, result.stderr).toBe(0)
  return result.stdout
}

function sqlite(database: string, sql: string) {
  python(
    [
      '-c',
      'import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); c.executescript(sys.argv[2]); c.commit(); c.close()',
      database,
      sql,
    ],
    database,
  )
}

function checked(database: string) {
  return JSON.parse(python(['-m', 'app.dbfile', 'check', database], database).trim())
}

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

/** Partial copies and restore folders, which no finished operation leaves. */
const leftovers = (folder: string) =>
  readdirSync(folder).filter((name) => /\.partial-|\.restored-/.test(name))

/** The sidecars beside a file that is not open, which a read must not leave. */
const sidecars = (path: string) =>
  ['-wal', '-shm', '-journal'].filter((suffix) => existsSync(`${path}${suffix}`))

test('back up writes a verified copy while the app stays open', async () => {
  const books = file('books.test.db')
  const out = join(workspace, 'disk')
  mkdirSync(out)
  const { app, page } = await launch()
  try {
    await choose(app, 'file-new', books)
    await servingFile(app, books)
    await addAccount(page, app, 'Synthetic Before')

    // The first dialog starts in the database's folder with a dated name.
    await choose(app, 'file-backup', null)
    await expect.poll(async () => (await recorded(app)).dialogs.length).toBe(2)
    const first = (await recorded(app)).dialogs[1]
    expect(dirname(first.defaultPath)).toBe(workspace)
    expect(basename(first.defaultPath)).toMatch(
      /^books backup \d{4}-\d{2}-\d{2} \d{4}\.test\.db$/,
    )

    const copy = join(out, 'books copy.test.db')
    let before = await boxCount(app)
    await choose(app, 'file-backup', copy)
    const done = await nextBox(app, before)
    expect(done.type).toBe('info')
    expect(done.detail).toContain(copy)
    expect(checked(copy)).toMatchObject({ ok: true, transactions: 0 })
    expect(leftovers(out)).toEqual([])
    if (process.platform !== 'win32') {
      expect(statSync(copy).mode & 0o777).toBe(0o600)
    }
    // The database stayed open and usable.
    expect((await shellState(app)).file).toBe(books)
    expect(await accounts(page, app)).toEqual(['Synthetic Before'])

    // The next dialog starts in the folder used last.
    await choose(app, 'file-backup', null)
    await expect.poll(async () => (await recorded(app)).dialogs.length).toBe(4)
    expect(dirname((await recorded(app)).dialogs[3].defaultPath)).toBe(out)

    // The open database and its sidecars are refused.
    for (const target of [books, `${books}-wal`]) {
      before = await boxCount(app)
      await choose(app, 'file-backup', target)
      expect((await nextBox(app, before)).message).toContain('is the open database')
    }
    // A name the shell added .db to is never overwritten.
    writeFileSync(join(out, 'taken.db'), 'keep me')
    before = await boxCount(app)
    await choose(app, 'file-backup', join(out, 'taken'))
    expect((await nextBox(app, before)).message).toContain('already exists')
    expect(readFileSync(join(out, 'taken.db'), 'utf8')).toBe('keep me')
    // The save dialog's own Replace overwrites.
    before = await boxCount(app)
    await choose(app, 'file-backup', copy)
    expect((await nextBox(app, before)).type).toBe('info')
  } finally {
    await app.close()
  }
})

test('restore puts a backup in place and trashes the previous file after', async () => {
  const books = file('books.test.db')
  const saved = file('saved.test.db')
  const { app, page } = await launch()
  try {
    await choose(app, 'file-new', books)
    await servingFile(app, books)
    await addAccount(page, app, 'Synthetic Kept')
    let before = await boxCount(app)
    await choose(app, 'file-backup', saved)
    await nextBox(app, before)
    await addAccount(page, app, 'Synthetic Later')
    const backupBytes = readFileSync(saved)

    // Cancelling the confirmation changes nothing.
    before = await boxCount(app)
    await choose(app, 'file-restore', saved, 1)
    const asked = await nextBox(app, before)
    expect(asked.message).toBe('Replace “books.test.db” with “saved.test.db”?')
    expect(asked.detail).toContain(`Open database: ${books}`)
    expect(asked.detail).toMatch(/Transactions: \d/)
    expect(await accounts(page, app)).toEqual(['Synthetic Kept', 'Synthetic Later'])

    before = await boxCount(app)
    await choose(app, 'file-restore', saved)
    const done = await nextBox(app, before, 2)
    expect(done.message).toBe('“books.test.db” was restored.')
    await servingFile(app, books)
    expect(await accounts(page, app)).toEqual(['Synthetic Kept'])
    const { trashed } = await recorded(app)
    expect(trashed).toEqual([
      { path: expect.stringContaining(`${books}.restored-`), files: ['books.test.db'] },
    ])
    expect(readFileSync(saved).equals(backupBytes)).toBe(true)
    expect(sidecars(saved)).toEqual([])
    expect(leftovers(workspace)).toEqual([])
  } finally {
    await app.close()
  }
})

test('restore refuses what it cannot restore and leaves the open file alone', async () => {
  const books = file('books.test.db')
  const text = file('text.test.db')
  const newer = file('newer.test.db')
  const locked = file('locked.test.db')
  writeFileSync(text, 'not a database\n')
  python(['-m', 'app.migrate'], newer)
  sqlite(newer, "UPDATE alembic_version SET version_num = '9999_from_later';")
  python(['-m', 'app.migrate'], locked)
  const holder = await holdLock(locked)
  const { app, page } = await launch()
  try {
    await choose(app, 'file-new', books)
    await servingFile(app, books)
    await addAccount(page, app, 'Synthetic Open')
    for (const [path, expected] of [
      [text, 'not a midinero database'],
      [newer, 'newer version of midinero'],
      [locked, 'another copy of midinero'],
      [books, 'is the open database'],
    ]) {
      const bytes = readFileSync(path)
      const before = await boxCount(app)
      await choose(app, 'file-restore', path)
      const box = await nextBox(app, before)
      expect(`${box.message} ${box.detail}`).toContain(expected)
      expect(readFileSync(path).equals(bytes)).toBe(true)
      expect((await shellState(app)).file).toBe(books)
    }
    expect(await accounts(page, app)).toEqual(['Synthetic Open'])
    expect((await recorded(app)).trashed).toEqual([])
  } finally {
    holder.kill()
    await app.close()
  }
})

test('a restore whose migration fails reopens the previous file intact', async () => {
  const books = file('books.test.db')
  const broken = file('broken.test.db')
  python(['-m', 'alembic', 'upgrade', '0026_import_fingerprint'], broken)
  // 0028 drops chat_model, which this view names, so the upgrade fails.
  sqlite(
    broken,
    'CREATE VIEW pin_chat_model AS SELECT chat_model FROM application_settings;',
  )
  const { app, page } = await launch()
  try {
    await choose(app, 'file-new', books)
    await servingFile(app, books)
    await addAccount(page, app, 'Synthetic Safe')
    const before = await boxCount(app)
    await choose(app, 'file-restore', broken)
    const box = await nextBox(app, before, 2)
    expect(box.message).toBe('“broken.test.db” could not be restored.')
    expect(box.detail).toContain('migrations exited')
    await servingFile(app, books)
    expect(await accounts(page, app)).toEqual(['Synthetic Safe'])
    expect(leftovers(workspace)).toEqual([])
    expect(sidecars(broken)).toEqual([])
    expect((await recorded(app)).trashed).toEqual([])
  } finally {
    await app.close()
  }
})

test('an old file is backed up before its upgrade, restored without one', async () => {
  const books = file('books.test.db')
  const old = file('old.test.db')
  python(['-m', 'alembic', 'upgrade', '0026_import_fingerprint'], old)
  const oldBytes = readFileSync(old)
  const { app, page } = await launch()
  try {
    await choose(app, 'file-open', old)
    await servingFile(app, old)
    const folder = join(APP_DIR, 'backups', backupSubfolder(realpathSync.native(old)))
    const [upgrade] = readdirSync(folder)
    expect(upgrade).toMatch(/^old before upgrade \d{8}-\d{6}\.test\.db$/)
    expect(readFileSync(join(folder, upgrade)).length).toBeGreaterThan(0)
    expect(oldBytes.length).toBeGreaterThan(0)

    // Open… refuses an automatic backup and points to Restore.
    let before = await boxCount(app)
    await choose(app, 'file-open', join(folder, upgrade))
    const refused = await nextBox(app, before)
    expect(refused.message).toContain('is an automatic backup')
    expect(refused.detail).toContain('Restore from Backup')
    expect((await shellState(app)).file).toBe(old)

    // Restore starts in this database's automatic backups folder, and the
    // migration after it takes no second pre-upgrade backup.
    await addAccount(page, app, 'Synthetic Upgraded')
    before = await boxCount(app)
    await choose(app, 'file-restore', join(folder, upgrade))
    expect((await nextBox(app, before, 2)).message).toBe('“old.test.db” was restored.')
    const { dialogs } = await recorded(app)
    expect(dialogs.at(-1)).toEqual({ kind: 'open', defaultPath: folder })
    expect(await accounts(page, app)).toEqual([])
    // The check before a restore may leave a lock file; never another backup.
    expect(readdirSync(folder).filter((name) => !name.endsWith('.lock'))).toEqual([
      upgrade,
    ])

    // Opening a file already at head takes no backup.
    await choose(app, 'file-new', books)
    await servingFile(app, books)
    expect(
      existsSync(join(APP_DIR, 'backups', backupSubfolder(realpathSync.native(books)))),
    ).toBe(false)
  } finally {
    await app.close()
  }
})
