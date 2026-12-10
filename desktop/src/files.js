/**
 * Which database file the shell opens, and what it remembers about them (#0426).
 *
 * The shell can create, open and switch between database files. The decisions
 * are here, as plain functions, so `e2e/lifecycle.spec.ts` can check them
 * without launching an app; `main.js` does the I/O.
 *
 * - **Where the dialogs start.** Always the default database directory, the
 *   one `backend/app/appdir.py` resolves (`<app dir>`), never the last-used one.
 * - **What opens at launch.** An inherited `MIDINERO_DATABASE_URL` (how the test
 *   suites point the shell at a disposable file), otherwise the last file
 *   opened if it still exists, otherwise `<app dir>/midinero.db`.
 * - **What is remembered.** The recent list and the last file live in the
 *   shell's own state file in the app directory, never in a database: a
 *   database never stores where the other databases are.
 * - **Backups (#0452).** Back Up…'s dialog starts in the folder used last, not
 *   the default directory: a backup belongs on another disk, and finding it
 *   every time discourages backing up. Restore from Backup… starts in the open
 *   database's automatic backups folder when it has one. A backup of a
 *   `*.test.db` keeps that suffix, so the test name rule covers it.
 * - **The settings copy.** `app.migrate` may copy old app-wide settings out of
 *   the launch database only (#0425); every other file is migrated with
 *   `MIDINERO_SETTINGS_COPY=0`, so a file someone else made cannot point chat
 *   at their endpoint or turn off the localhost token.
 */

import { createHash } from 'node:crypto'
import { basename, dirname, isAbsolute, join, relative, resolve } from 'node:path'

/** The default database's name, the same as `appdir.database_path`. */
export const DEFAULT_DATABASE = 'midinero.db'
/** The shell's own state: the recent list and the last file opened. */
export const STATE_FILE = 'desktop-state.json'
/** How many files Open Recent lists. */
export const RECENT_LIMIT = 10
/** The open and save dialogs show midinero databases. */
export const DATABASE_FILTERS = Object.freeze([
  { name: 'midinero database', extensions: ['db'] },
])
/** SQLite's files beside a database, moved to the trash with it on Replace. */
export const SIDECAR_SUFFIXES = Object.freeze(['-wal', '-shm', '-journal'])
/** The automatic backups folder under the application directory (#0457). */
export const BACKUPS_FOLDER = 'backups'
/** A test database's suffix, which its backups keep (#0452). */
export const TEST_SUFFIX = '.test.db'

/**
 * The directory the default database lives in, and the dialogs start in.
 *
 * @param {{ appDir: string | null, packaged: boolean, userData: string, repoRoot: string }} options
 */
export function defaultDirectory({ appDir, packaged, userData, repoRoot }) {
  if (appDir) return resolve(appDir)
  return packaged ? userData : repoRoot
}

/** @param {string} directory */
export function defaultDatabase(directory) {
  return join(directory, DEFAULT_DATABASE)
}

/**
 * A database URL for *path*, in the spelling `app/sql_query.py` reads.
 * @param {string} path
 */
export function databaseUrl(path) {
  return `sqlite+aiosqlite:///${resolve(path).replaceAll('\\', '/')}`
}

/**
 * The file a SQLite URL names, or null for none (in memory, or not SQLite).
 * @param {string} url
 */
export function pathFromUrl(url) {
  const match = /^sqlite(?:\+\w+)?:\/\/\/(.*)$/.exec(url.trim())
  if (!match || !match[1] || match[1] === ':memory:') return null
  return decodeURIComponent(match[1])
}

/**
 * @typedef {{ recent: string[], last: string | null, backupFolder: string | null }} State
 */

/**
 * The shell's state, tolerating a missing or damaged file.
 *
 * @param {string | null} text
 * @returns {State}
 */
export function parseState(text) {
  /** @type {unknown} */
  let raw = null
  try {
    raw = text ? JSON.parse(text) : null
  } catch {
    raw = null
  }
  const object =
    raw && typeof raw === 'object' ? /** @type {Record<string, unknown>} */ (raw) : {}
  const recent = Array.isArray(object.recent)
    ? object.recent.filter((item) => typeof item === 'string').slice(0, RECENT_LIMIT)
    : []
  const last = typeof object.last === 'string' ? object.last : null
  const backupFolder =
    typeof object.backupFolder === 'string' ? object.backupFolder : null
  return { recent, last, backupFolder }
}

/**
 * The state after *path* was opened: first in the list, and the last file.
 *
 * @param {State} state
 * @param {string} path
 * @returns {State}
 */
export function remember(state, path) {
  const file = resolve(path)
  return {
    ...state,
    recent: [file, ...state.recent.filter((item) => item !== file)].slice(
      0,
      RECENT_LIMIT,
    ),
    last: file,
  }
}

/**
 * The state with the recent list cleared. The last file is kept, so the next
 * launch still opens the books the user was in.
 *
 * @param {State} state
 * @returns {State}
 */
export function clearRecent(state) {
  return { ...state, recent: [] }
}

/**
 * The state after a backup was written into *folder*, where the next one starts.
 *
 * @param {State} state
 * @param {string} folder
 * @returns {State}
 */
export function rememberBackupFolder(state, folder) {
  return { ...state, backupFolder: resolve(folder) }
}

/**
 * Open Recent's entries. A file that no longer exists is shown as missing and
 * cannot be opened.
 *
 * @param {{ recent: string[] }} state
 * @param {(path: string) => boolean} exists
 * @returns {{ path: string, label: string, missing: boolean }[]}
 */
export function recentEntries(state, exists) {
  return state.recent.map((path) => {
    const missing = !exists(path)
    return {
      path,
      label: missing
        ? `${basename(path)} (missing) — ${path}`
        : `${basename(path)} — ${path}`,
      missing,
    }
  })
}

/**
 * The file the first backend opens.
 *
 * @param {{ inheritedUrl: string | null, state: { last: string | null },
 *           exists: (path: string) => boolean, directory: string }} options
 * @returns {{ path: string | null, url: string, inherited: boolean }}
 */
export function launchDatabase({ inheritedUrl, state, exists, directory }) {
  if (inheritedUrl) {
    return { path: pathFromUrl(inheritedUrl), url: inheritedUrl, inherited: true }
  }
  const path =
    state.last && exists(state.last) ? state.last : defaultDatabase(directory)
  return { path, url: databaseUrl(path), inherited: false }
}

/**
 * Whether `app.migrate` may copy old app-wide settings from this file (#0425):
 * only the launch configuration's own database.
 *
 * @param {{ path: string | null, inherited: boolean, directory: string,
 *           same: (a: string, b: string) => boolean }} options
 */
export function settingsCopyAllowed({ path, inherited, directory, same }) {
  if (inherited) return true
  return path !== null && same(path, defaultDatabase(directory))
}

/**
 * A save dialog's answer as a database path: `.db` is added when missing.
 * @param {string} path
 */
export function withDatabaseExtension(path) {
  return path.toLowerCase().endsWith('.db') ? path : `${path}.db`
}

/**
 * The database and its SQLite sidecars, which go to the trash together.
 * @param {string} path
 */
export function databaseFiles(path) {
  return [path, ...SIDECAR_SUFFIXES.map((suffix) => `${path}${suffix}`)]
}

/**
 * @typedef {object} TrashIo
 * @property {(path: string) => boolean} exists
 * @property {(prefix: string) => string} makeFolder a new, empty folder
 * @property {(from: string, to: string) => void} rename
 * @property {(path: string) => void} removeFolder an empty one
 * @property {(path: string) => Promise<void>} trash
 */

/**
 * Replace's move to the trash (#0447): the database and its sidecars go into
 * one new folder beside it, and the folder goes to the trash, so the file and
 * its WAL stay together there. On any failure every file is put back first.
 * The caller holds the database's lock for the whole call.
 *
 * @param {string} path
 * @param {TrashIo} io
 * @returns {Promise<void>}
 */
export async function trashDatabase(path, io) {
  const folder = io.makeFolder(`${path}.replaced-`)
  /** @type {[string, string][]} */
  const moved = []
  try {
    for (const part of databaseFiles(path)) {
      if (!io.exists(part)) continue
      const aside = join(folder, basename(part))
      io.rename(part, aside)
      moved.push([part, aside])
    }
    await io.trash(folder)
  } catch (error) {
    try {
      for (const [part, aside] of moved.reverse()) io.rename(aside, part)
      io.removeFolder(folder)
    } catch (restoreError) {
      throw new Error(
        `“${basename(path)}” was only partly moved; its files are in “${folder}”.`,
        { cause: restoreError },
      )
    }
    throw error
  }
}

// ---- backup and restore (#0452) ----------------------------------------------

/**
 * A database's name without its suffix, and the suffix its backups get.
 * The same rule as `split_name` in `backend/app/backup.py`.
 *
 * @param {string} path
 */
export function splitName(path) {
  const name = basename(path)
  const lower = name.toLowerCase()
  if (lower.endsWith(TEST_SUFFIX)) {
    return { stem: name.slice(0, -TEST_SUFFIX.length), suffix: TEST_SUFFIX }
  }
  if (lower.endsWith('.db')) return { stem: name.slice(0, -3), suffix: '.db' }
  return { stem: name, suffix: '.db' }
}

/** @param {number} value */
const pad = (value) => String(value).padStart(2, '0')

/**
 * A local time as `YYYY-MM-DD HH:MM`.
 * @param {Date} date
 */
export function formatStamp(date) {
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
    `${pad(date.getHours())}:${pad(date.getMinutes())}`
  )
}

/**
 * Back Up…'s default name: `<name> backup YYYY-MM-DD HHMM.db`.
 *
 * @param {string} database
 * @param {Date} date
 */
export function manualBackupName(database, date) {
  const { stem, suffix } = splitName(database)
  const day = `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
  return `${stem} backup ${day} ${pad(date.getHours())}${pad(date.getMinutes())}${suffix}`
}

/**
 * Where Back Up…'s dialog starts: the folder used last, else the database's.
 *
 * @param {{ database: string, folder: string | null, date: Date,
 *           exists: (path: string) => boolean }} options
 */
export function backupDialogPath({ database, folder, date, exists }) {
  const start = folder && exists(folder) ? folder : dirname(database)
  return join(start, manualBackupName(database, date))
}

/**
 * Whether *candidate* is *database* or one of the files SQLite keeps beside it,
 * which a backup must never be written over or restored from.
 *
 * @param {string} candidate
 * @param {string} database
 * @param {(a: string, b: string) => boolean} same
 */
export function isDatabaseOrSidecar(candidate, database, same) {
  return [...databaseFiles(database), `${database}.lock`].some((part) =>
    same(candidate, part),
  )
}

/**
 * The automatic backups folder under the application directory.
 * @param {string} directory
 */
export function backupsRoot(directory) {
  return join(directory, BACKUPS_FOLDER)
}

/**
 * The subfolder holding one database's automatic backups:
 * `<name>-<first 12 hex digits of the SHA-256 of its resolved path>`, the same
 * as `subfolder_name` in `backend/app/backup.py`.
 *
 * @param {string} resolvedPath
 */
export function backupSubfolder(resolvedPath) {
  const digest = createHash('sha256').update(resolvedPath, 'utf8').digest('hex')
  return `${splitName(resolvedPath).stem}-${digest.slice(0, 12)}`
}

/**
 * Whether *path* is inside *folder* (both resolved).
 *
 * @param {string} path
 * @param {string} folder
 */
export function insideFolder(path, folder) {
  const offset = relative(folder, path)
  return offset !== '' && !offset.startsWith('..') && !isAbsolute(offset)
}

/**
 * Where Restore from Backup…'s dialog starts: the open database's automatic
 * backups folder when it exists, otherwise the database's own folder.
 *
 * @param {{ database: string, root: string, exists: (path: string) => boolean }} options
 */
export function restoreDialogDirectory({ database, root, exists }) {
  const folder = join(root, backupSubfolder(database))
  return exists(folder) ? folder : dirname(database)
}

/**
 * The date and time a backup's name says it was taken, or null.
 * @param {string} path
 */
export function backupNameDate(path) {
  const name = basename(path)
  const manual =
    / backup (\d{4}-\d{2}-\d{2}) (\d{2})(\d{2})(?:-\d+)?(?:\.test)?\.db$/i.exec(name)
  if (manual) return `${manual[1]} ${manual[2]}:${manual[3]}`
  const automatic =
    / before [a-z][a-z0-9-]* (\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})(?:-\d+)?(?:\.test)?\.db$/.exec(
      name,
    )
  if (automatic) {
    const [, year, month, day, hour, minute, second] = automatic
    return `${year}-${month}-${day} ${hour}:${minute}:${second}`
  }
  return null
}

/**
 * The confirmation Restore from Backup… asks before replacing the open file.
 *
 * @param {{ database: string, backup: string, modified: Date,
 *           transactions: number | null | undefined,
 *           newest: string | null | undefined }} options
 */
export function restoreConfirmation({
  database,
  backup,
  modified,
  transactions,
  newest,
}) {
  const count =
    typeof transactions === 'number' ? transactions.toLocaleString('en-US') : 'unknown'
  return {
    message: `Replace “${basename(database)}” with “${basename(backup)}”?`,
    detail: [
      `Open database: ${database}`,
      `Backup: ${backup}`,
      `Date in its name: ${backupNameDate(backup) ?? 'none'}`,
      `Modified: ${formatStamp(modified)}`,
      `Newest transaction: ${newest ?? 'none'}`,
      `Transactions: ${count}`,
      '',
      'The open database goes to the trash once the backup is open. ' +
        'The backup file itself is not changed.',
    ].join('\n'),
  }
}

/**
 * @typedef {object} RestoreIo
 * @property {() => Promise<void>} stop stop the backend serving the database
 * @property {(path: string) => Promise<{ ok: boolean, message?: string,
 *   holding: () => boolean, release: () => Promise<void> }>} hold
 * @property {(path: string) => boolean} exists
 * @property {(prefix: string) => string} makeFolder a new, empty folder
 * @property {(from: string, to: string) => void} rename
 * @property {(path: string) => void} remove a file
 * @property {(path: string) => void} removeFolder an empty one
 * @property {(from: string, to: string) => Promise<void>} copy the verified
 *   copy (#0454); rejects with the reason
 * @property {() => Promise<void>} start a backend on the database's path;
 *   rejects when the migration or the start fails, having stopped it
 * @property {(path: string) => Promise<void>} trash
 */

/**
 * Put *backup* in place of the database at *path* (#0456).
 *
 * The previous file and its sidecars move into a new `<file>.restored-*` folder
 * beside it and stay there until the restored copy is serving; only then does
 * the folder go to the trash. If the copy, the migration or the start fails,
 * the restored copy is deleted, the previous files are moved back, and the
 * error is rethrown: the caller then reopens the previous file. The backup is
 * only ever read.
 *
 * Resolves with the folder still holding the previous file when only the
 * trash failed, and the restored database is open.
 *
 * @param {{ path: string, backup: string, io: RestoreIo }} options
 * @returns {Promise<{ leftover: string | null, trashError: unknown }>}
 */
export async function restoreDatabase({ path, backup, io }) {
  await io.stop()
  const held = await io.hold(path)
  if (!held.ok) {
    await held.release()
    throw new Error(held.message ?? 'It is open in another copy of midinero.')
  }
  /** @type {[string, string][]} */
  const moved = []
  /** @type {string | null} */
  let folder = null
  let released = false
  const release = async () => {
    if (released) return
    released = true
    await held.release()
  }
  try {
    folder = io.makeFolder(`${path}.restored-`)
    for (const part of databaseFiles(path)) {
      if (!io.exists(part)) continue
      if (!held.holding()) throw new Error('Its lock was lost.')
      const aside = join(folder, basename(part))
      io.rename(part, aside)
      moved.push([part, aside])
    }
    await io.copy(backup, path)
    await release()
    await io.start()
  } catch (error) {
    try {
      for (const part of databaseFiles(path)) {
        if (io.exists(part)) io.remove(part)
      }
      for (const [part, aside] of moved.reverse()) io.rename(aside, part)
      if (folder) io.removeFolder(folder)
    } catch (restoreError) {
      await release()
      throw new Error(
        `“${basename(path)}” could not be put back; its files are in “${folder}”.`,
        { cause: restoreError },
      )
    }
    await release()
    throw error
  }
  try {
    await io.trash(folder)
  } catch (trashError) {
    return { leftover: folder, trashError }
  }
  return { leftover: null, trashError: null }
}

/**
 * The window title, naming the open file.
 * @param {string | null} path
 */
export function windowTitle(path) {
  return path ? `${basename(path)} — midinero` : 'midinero'
}
