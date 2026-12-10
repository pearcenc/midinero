/**
 * Which database file the shell opens, and what it remembers (#0426), checked
 * without launching an application.
 */
import { createHash } from 'node:crypto'
import { join, normalize, resolve, sep } from 'node:path'

import { expect, test } from '@playwright/test'

import {
  DATABASE_FILTERS,
  RECENT_LIMIT,
  backupDialogPath,
  backupNameDate,
  backupSubfolder,
  backupsRoot,
  clearRecent,
  databaseFiles,
  databaseUrl,
  defaultDatabase,
  defaultDirectory,
  formatStamp,
  insideFolder,
  isDatabaseOrSidecar,
  launchDatabase,
  manualBackupName,
  parseState,
  pathFromUrl,
  recentEntries,
  remember,
  rememberBackupFolder,
  restoreConfirmation,
  restoreDatabase,
  restoreDialogDirectory,
  settingsCopyAllowed,
  splitName,
  trashDatabase,
  windowTitle,
  withDatabaseExtension,
} from '../src/files.js'

const same = (a: string, b: string) => a === b

test('dialogs start in the default database directory, never the last one used', () => {
  expect(
    defaultDirectory({
      appDir: '/data/override',
      packaged: true,
      userData: '/user',
      repoRoot: '/repo',
    }),
  ).toBe(resolve('/data/override'))
  expect(
    defaultDirectory({
      appDir: null,
      packaged: true,
      userData: '/user',
      repoRoot: '/repo',
    }),
  ).toBe('/user')
  expect(
    defaultDirectory({
      appDir: null,
      packaged: false,
      userData: '/user',
      repoRoot: '/repo',
    }),
  ).toBe('/repo')
  expect(defaultDatabase('/user')).toBe(join('/user', 'midinero.db'))
  expect(DATABASE_FILTERS).toEqual([{ name: 'midinero database', extensions: ['db'] }])
})

test('a database URL round-trips to its path', () => {
  const windows = process.platform === 'win32'
  const path = windows ? 'C:\\books\\Household.db' : '/books/Household.db'
  const url = databaseUrl(path)
  expect(url).toBe(
    windows
      ? 'sqlite+aiosqlite:///C:/books/Household.db'
      : 'sqlite+aiosqlite:////books/Household.db',
  )
  expect(pathFromUrl(url)).toBe(windows ? 'C:/books/Household.db' : path)
  expect(pathFromUrl('sqlite+aiosqlite:///given.test.db')).toBe('given.test.db')
  expect(pathFromUrl('sqlite+aiosqlite:///:memory:')).toBeNull()
  expect(pathFromUrl('postgresql://host/db')).toBeNull()
})

test('a missing or damaged state file is an empty one', () => {
  const empty = { recent: [], last: null, backupFolder: null }
  expect(parseState(null)).toEqual(empty)
  expect(parseState('{not json')).toEqual(empty)
  expect(parseState('{"recent": ["/a.db", 3], "last": 7, "backupFolder": 1}')).toEqual({
    recent: ['/a.db'],
    last: null,
    backupFolder: null,
  })
  expect(parseState('{"backupFolder": "/disk"}').backupFolder).toBe('/disk')
})

test('opening a file puts it first, once, and makes it the last file', () => {
  let state = parseState(null)
  state = remember(state, '/a.db')
  state = remember(state, '/b.db')
  state = remember(state, '/a.db')
  expect(state).toEqual({
    recent: [resolve('/a.db'), resolve('/b.db')],
    last: resolve('/a.db'),
    backupFolder: null,
  })
  for (let index = 0; index < RECENT_LIMIT + 5; index += 1) {
    state = remember(state, `/many-${index}.db`)
  }
  expect(state.recent).toHaveLength(RECENT_LIMIT)
  expect(clearRecent(state)).toEqual({
    recent: [],
    last: state.last,
    backupFolder: null,
  })
  // The backup folder survives both.
  state = rememberBackupFolder(state, '/disk/backups')
  expect(remember(state, '/c.db').backupFolder).toBe(resolve('/disk/backups'))
  expect(clearRecent(state).backupFolder).toBe(resolve('/disk/backups'))
})

test('a recent file that no longer exists is shown as missing', () => {
  const entries = recentEntries(
    { recent: ['/here.db', '/gone.db'] },
    (path) => path === '/here.db',
  )
  expect(entries.map((entry) => entry.missing)).toEqual([false, true])
  expect(entries[1].label).toContain('(missing)')
})

test('launch opens an inherited URL, else the last file, else the default', () => {
  const directory = '/app'
  expect(
    launchDatabase({
      inheritedUrl: 'sqlite+aiosqlite:///given.test.db',
      state: { last: '/last.db' },
      exists: () => true,
      directory,
    }),
  ).toEqual({
    path: 'given.test.db',
    url: 'sqlite+aiosqlite:///given.test.db',
    inherited: true,
  })
  expect(
    launchDatabase({
      inheritedUrl: null,
      state: { last: '/last.db' },
      exists: () => true,
      directory,
    }),
  ).toEqual({ path: '/last.db', url: databaseUrl('/last.db'), inherited: false })
  // The last file was deleted: the default database opens instead.
  expect(
    launchDatabase({
      inheritedUrl: null,
      state: { last: '/last.db' },
      exists: () => false,
      directory,
    }),
  ).toEqual({
    path: join('/app', 'midinero.db'),
    url: databaseUrl(join('/app', 'midinero.db')),
    inherited: false,
  })
})

test('only the launch database may seed the settings file (#0425)', () => {
  const directory = '/app'
  expect(
    settingsCopyAllowed({
      path: join(directory, 'midinero.db'),
      inherited: false,
      directory,
      same,
    }),
  ).toBe(true)
  expect(
    settingsCopyAllowed({
      path: '/elsewhere/midinero.db',
      inherited: false,
      directory,
      same,
    }),
  ).toBe(false)
  expect(
    settingsCopyAllowed({
      path: join(directory, 'Business.db'),
      inherited: false,
      directory,
      same,
    }),
  ).toBe(false)
  expect(
    settingsCopyAllowed({ path: 'given.test.db', inherited: true, directory, same }),
  ).toBe(true)
})

test('Replace moves the database and its sidecars, and New adds .db', () => {
  expect(databaseFiles('/b/Old.db')).toEqual([
    '/b/Old.db',
    '/b/Old.db-wal',
    '/b/Old.db-shm',
    '/b/Old.db-journal',
  ])
  expect(withDatabaseExtension('/b/New')).toBe('/b/New.db')
  expect(withDatabaseExtension('/b/New.DB')).toBe('/b/New.DB')
})

test('the window title names the open file', () => {
  expect(windowTitle('/books/Household.db')).toBe('Household.db — midinero')
  expect(windowTitle(null)).toBe('midinero')
})

const FOLDER = '/b/Old.db.replaced-X'

/** A file system of names only: what exists, and every call made on it. */
function fakeIo(present: string[], fail: { rename?: string; trash?: boolean } = {}) {
  const files = new Set(present)
  const calls: string[] = []
  const io = {
    exists: (path: string) => files.has(path),
    makeFolder: (prefix: string) => {
      calls.push(`mkdir ${prefix}X`)
      return `${prefix}X`
    },
    rename: (from: string, to: string) => {
      if (fail.rename === from) throw new Error(`cannot move ${from}`)
      if (!files.delete(from)) throw new Error(`no ${from}`)
      files.add(to)
      calls.push(`mv ${from} ${to}`)
    },
    removeFolder: (path: string) => {
      calls.push(`rmdir ${path}`)
    },
    trash: async (path: string) => {
      if (fail.trash) throw new Error('no trash here')
      for (const file of [...files])
        if (normalize(file).startsWith(normalize(path) + sep)) files.delete(file)
      calls.push(`trash ${path}`)
    },
  }
  return { io, files, calls }
}

test('replace sends the file and its sidecars to the trash in one folder', async () => {
  const { io, files, calls } = fakeIo(['/b/Old.db', '/b/Old.db-wal', '/b/Other.db'])
  await trashDatabase('/b/Old.db', io)
  expect(calls).toEqual([
    'mkdir /b/Old.db.replaced-X',
    `mv /b/Old.db ${join(FOLDER, 'Old.db')}`,
    `mv /b/Old.db-wal ${join(FOLDER, 'Old.db-wal')}`,
    'trash /b/Old.db.replaced-X',
  ])
  expect([...files]).toEqual(['/b/Other.db'])
})

test('a trash that fails puts every file back where it was', async () => {
  const { io, files, calls } = fakeIo(['/b/Old.db', '/b/Old.db-wal', '/b/Old.db-shm'], {
    trash: true,
  })
  await expect(trashDatabase('/b/Old.db', io)).rejects.toThrow('no trash here')
  expect([...files].sort()).toEqual(['/b/Old.db', '/b/Old.db-shm', '/b/Old.db-wal'])
  expect(calls.at(-1)).toBe('rmdir /b/Old.db.replaced-X')
})

test('a sidecar that cannot move leaves the file and its WAL together', async () => {
  const { io, files } = fakeIo(['/b/Old.db', '/b/Old.db-wal'], {
    rename: '/b/Old.db-wal',
  })
  await expect(trashDatabase('/b/Old.db', io)).rejects.toThrow('cannot move')
  expect([...files].sort()).toEqual(['/b/Old.db', '/b/Old.db-wal'])
})

test('files that cannot be put back are reported with the folder holding them', async () => {
  const { io } = fakeIo(['/b/Old.db', '/b/Old.db-wal'], {
    trash: true,
    rename: join(FOLDER, 'Old.db-wal'),
  })
  await expect(trashDatabase('/b/Old.db', io)).rejects.toThrow(
    '“Old.db” was only partly moved; its files are in “/b/Old.db.replaced-X”.',
  )
})

// ---- backup and restore (#0452) ------------------------------------------------

const WHEN = new Date(2026, 10, 23, 9, 5, 7)

test('a backup is named after its database and keeps the test suffix', () => {
  expect(splitName('/b/Household.db')).toEqual({ stem: 'Household', suffix: '.db' })
  expect(splitName('/b/books.test.db')).toEqual({ stem: 'books', suffix: '.test.db' })
  expect(splitName('/b/plain')).toEqual({ stem: 'plain', suffix: '.db' })
  expect(manualBackupName('/b/Household.db', WHEN)).toBe(
    'Household backup 2026-11-23 0905.db',
  )
  expect(manualBackupName('/b/books.test.db', WHEN)).toBe(
    'books backup 2026-11-23 0905.test.db',
  )
  expect(formatStamp(WHEN)).toBe('2026-11-23 09:05')
})

test('Back Up starts in the folder used last, else the database folder', () => {
  const exists = (path: string) => path === '/disk'
  expect(
    backupDialogPath({ database: '/b/Household.db', folder: null, date: WHEN, exists }),
  ).toBe(join('/b', 'Household backup 2026-11-23 0905.db'))
  expect(
    backupDialogPath({
      database: '/b/Household.db',
      folder: '/disk',
      date: WHEN,
      exists,
    }),
  ).toBe(join('/disk', 'Household backup 2026-11-23 0905.db'))
  // A remembered folder that is gone (an unplugged disk) falls back.
  expect(
    backupDialogPath({
      database: '/b/Household.db',
      folder: '/gone',
      date: WHEN,
      exists,
    }),
  ).toBe(join('/b', 'Household backup 2026-11-23 0905.db'))
})

test('the open database and its sidecars are never a backup destination', () => {
  for (const suffix of ['', '-wal', '-shm', '-journal', '.lock']) {
    expect(isDatabaseOrSidecar(`/b/Old.db${suffix}`, '/b/Old.db', same)).toBe(true)
  }
  expect(isDatabaseOrSidecar('/b/Old backup.db', '/b/Old.db', same)).toBe(false)
})

test('each database has its own automatic backups subfolder', () => {
  const digest = createHash('sha256').update('/b/books.test.db').digest('hex')
  expect(backupSubfolder('/b/books.test.db')).toBe(`books-${digest.slice(0, 12)}`)
  expect(backupSubfolder('/a/books.test.db')).not.toBe(
    backupSubfolder('/b/books.test.db'),
  )
  expect(backupsRoot('/app')).toBe(join('/app', 'backups'))
  expect(
    insideFolder(join('/app', 'backups', 'x', 'y.db'), join('/app', 'backups')),
  ).toBe(true)
  expect(insideFolder(join('/app', 'backups'), join('/app', 'backups'))).toBe(false)
  expect(
    insideFolder(join('/app', 'backupsish', 'y.db'), join('/app', 'backups')),
  ).toBe(false)
  const folder = join('/app', 'backups', backupSubfolder('/b/books.test.db'))
  expect(
    restoreDialogDirectory({
      database: '/b/books.test.db',
      root: join('/app', 'backups'),
      exists: (path) => path === folder,
    }),
  ).toBe(folder)
  expect(
    restoreDialogDirectory({
      database: '/b/books.test.db',
      root: join('/app', 'backups'),
      exists: () => false,
    }),
  ).toBe('/b')
})

test('the confirmation describes the backup and names both files', () => {
  expect(backupNameDate('/x/Household backup 2026-11-23 0905.db')).toBe(
    '2026-11-23 09:05',
  )
  expect(backupNameDate('/x/books before upgrade 20261123-090507-2.test.db')).toBe(
    '2026-11-23 09:05:07',
  )
  expect(backupNameDate('/x/Anything.db')).toBeNull()
  const { message, detail } = restoreConfirmation({
    database: '/b/Household.db',
    backup: '/disk/Household backup 2026-11-23 0905.db',
    modified: WHEN,
    transactions: 12345,
    newest: '2026-11-20',
  })
  expect(message).toBe(
    'Replace “Household.db” with “Household backup 2026-11-23 0905.db”?',
  )
  expect(detail).toContain('Open database: /b/Household.db')
  expect(detail).toContain('Backup: /disk/Household backup 2026-11-23 0905.db')
  expect(detail).toContain('Date in its name: 2026-11-23 09:05')
  expect(detail).toContain('Modified: 2026-11-23 09:05')
  expect(detail).toContain('Newest transaction: 2026-11-20')
  expect(detail).toContain('Transactions: 12,345')
})

/** A file system of names and contents, a lock, and a backend that may fail. */
function restoreIo(
  present: Record<string, string>,
  fail: { hold?: boolean; copy?: boolean; start?: boolean; trash?: boolean } = {},
) {
  const files = new Map(Object.entries(present))
  const calls: string[] = []
  let locked = false
  const io = {
    stop: async () => {
      calls.push('stop')
    },
    hold: async () => {
      calls.push('hold')
      locked = !fail.hold
      return {
        ok: !fail.hold,
        message: fail.hold ? 'It is open in another copy.' : undefined,
        holding: () => locked,
        release: async () => {
          if (locked) calls.push('release')
          locked = false
        },
      }
    },
    exists: (path: string) => files.has(path),
    makeFolder: (prefix: string) => {
      calls.push(`mkdir ${prefix}X`)
      return `${prefix}X`
    },
    rename: (from: string, to: string) => {
      const content = files.get(from)
      if (content === undefined) throw new Error(`no ${from}`)
      files.delete(from)
      files.set(to, content)
      calls.push(`mv ${from} ${to}`)
    },
    remove: (path: string) => {
      files.delete(path)
      calls.push(`rm ${path}`)
    },
    removeFolder: (path: string) => {
      calls.push(`rmdir ${path}`)
    },
    copy: async (from: string, to: string) => {
      if (!locked) throw new Error('copied without the lock')
      if (fail.copy) throw new Error('The copy failed its integrity check.')
      files.set(to, `copy of ${files.get(from)}`)
      calls.push(`copy ${from} ${to}`)
    },
    start: async () => {
      if (locked) throw new Error('started while the lock was held')
      calls.push('start')
      if (fail.start) {
        files.set('/b/Old.db-wal', 'a failed migration')
        throw new Error('migrations exited with code 1')
      }
    },
    trash: async (path: string) => {
      if (fail.trash) throw new Error('no trash here')
      for (const file of [...files.keys()])
        if (normalize(file).startsWith(normalize(path) + sep)) files.delete(file)
      calls.push(`trash ${path}`)
    },
  }
  return { io, files, calls }
}

const RESTORED = '/b/Old.db.restored-X'
const BEFORE = {
  '/b/Old.db': 'previous',
  '/b/Old.db-wal': 'previous wal',
  '/k/B.db': 'backup',
}

test('a restore keeps the previous file until the restored one serves', async () => {
  const { io, files, calls } = restoreIo(BEFORE)
  const outcome = await restoreDatabase({ path: '/b/Old.db', backup: '/k/B.db', io })
  expect(outcome).toEqual({ leftover: null, trashError: null })
  expect(calls).toEqual([
    'stop',
    'hold',
    `mkdir ${RESTORED}`,
    `mv /b/Old.db ${join(RESTORED, 'Old.db')}`,
    `mv /b/Old.db-wal ${join(RESTORED, 'Old.db-wal')}`,
    'copy /k/B.db /b/Old.db',
    'release',
    'start',
    `trash ${RESTORED}`,
  ])
  expect(Object.fromEntries(files)).toEqual({
    '/b/Old.db': 'copy of backup',
    '/k/B.db': 'backup',
  })
})

for (const point of ['copy', 'start'] as const) {
  test(`a restore whose ${point} fails puts the previous file back`, async () => {
    const { io, files, calls } = restoreIo(BEFORE, { [point]: true })
    await expect(
      restoreDatabase({ path: '/b/Old.db', backup: '/k/B.db', io }),
    ).rejects.toThrow(point === 'copy' ? 'integrity check' : 'migrations exited')
    expect(Object.fromEntries(files)).toEqual(BEFORE)
    expect(calls).toContain(`rmdir ${RESTORED}`)
    if (point === 'copy') {
      // The lock is released only once every file is back.
      expect(calls.indexOf('release')).toBeGreaterThan(
        calls.indexOf(`rmdir ${RESTORED}`),
      )
    }
    expect(calls).not.toContain(`trash ${RESTORED}`)
  })
}

test('a restore whose lock is refused changes nothing', async () => {
  const { io, files, calls } = restoreIo(BEFORE, { hold: true })
  await expect(
    restoreDatabase({ path: '/b/Old.db', backup: '/k/B.db', io }),
  ).rejects.toThrow('another copy')
  expect(Object.fromEntries(files)).toEqual(BEFORE)
  expect(calls).toEqual(['stop', 'hold'])
})

test('a restore whose trash fails stays open and names the folder', async () => {
  const { io, files } = restoreIo(BEFORE, { trash: true })
  const outcome = await restoreDatabase({ path: '/b/Old.db', backup: '/k/B.db', io })
  expect(outcome.leftover).toBe(RESTORED)
  expect(files.get('/b/Old.db')).toBe('copy of backup')
  expect(files.get(join(RESTORED, 'Old.db'))).toBe('previous')
})
