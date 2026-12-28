/**
 * The Electron main process: it owns the window and the backend (story #0312).
 *
 * The renderer is the existing SPA over HTTP, loaded from
 * `http://127.0.0.1:<port>` rather than `file://`, because three things in the
 * frontend depend on being served: every API call is a relative path, the
 * router uses `createWebHistory()` so a deep link arrives as a request for a
 * path that is not a file, and chat is SSE. `app/spa.py` already serves all
 * three. There is therefore **no privileged bridge and no preload script** —
 * the window is a browser pointed at the app, so context isolation is on and
 * node integration is off with nothing asking for an exception.
 *
 * The shell can switch database files (#0426): File › New…, Open… and Open
 * Recent check the chosen file, stop the current backend and wait for it to
 * exit, then start a new one on the file and load its origin. One backend runs
 * at a time, and everything that belongs to one backend lives on its
 * `Backend` record rather than in module state.
 *
 * File › Back Up… copies the open database through `python -m app.backup`
 * while its backend keeps serving, and File › Restore from Backup… puts a
 * backup in its place with the sequence in `restoreDatabase` (#0452).
 *
 * The decisions this file carries out live in `src/lifecycle.js`,
 * `src/backend.js` and `src/files.js`, where they can be checked without
 * launching an app.
 */

import {
  createWriteStream,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  realpathSync,
  renameSync,
  rmdirSync,
  statSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs'
import { randomBytes } from 'node:crypto'
import { createServer } from 'node:net'
import { basename, dirname, join, resolve } from 'node:path'
import { execFile, spawn } from 'node:child_process'
import { clearTimeout, setTimeout } from 'node:timers'
import { fileURLToPath } from 'node:url'

import * as electron from 'electron'
import { app, BrowserWindow, Menu, dialog, protocol, shell } from 'electron'

import { backendLayout, missingPiece } from './backend.js'
import { failurePageUrl } from './failure.js'
import {
  DATABASE_FILTERS,
  STATE_FILE,
  backupDialogPath,
  backupsRoot,
  clearRecent,
  databaseUrl,
  defaultDirectory,
  insideFolder,
  isDatabaseOrSidecar,
  launchDatabase,
  parseState,
  recentEntries,
  remember,
  rememberBackupFolder,
  restoreConfirmation,
  restoreDatabase,
  restoreDialogDirectory,
  settingsCopyAllowed,
  trashDatabase,
  windowTitle,
  withDatabaseExtension,
} from './files.js'
import {
  CHANNEL_FD,
  SCHEME_PRIVILEGES,
  SandboxHost,
  harnessDirectory,
} from './sandbox.js'
import { desktopRequestAllowed, desktopRequestHeaders } from './localhost.js'
import {
  backendOrigin,
  backendEnvironment,
  choosePort,
  healthUrl,
  isExternalUrl,
  waitForHealth,
  WEB_PREFERENCES,
} from './lifecycle.js'

// The application directory `backend/app/appdir.py` chooses is named `midinero`
// (#0311). Electron derives its default paths from the application name.
app.setName('midinero')

// The hidden sandbox renderer's scheme must be privileged before the app is
// ready: a secure, standard origin is what gives it cross-origin isolation (#0403).
protocol.registerSchemesAsPrivileged([SCHEME_PRIVILEGES])

// Keep Electron's cache and logs with the database when the app directory is
// overridden. Windows uses local rather than roaming application data (#0311).
const appDir =
  process.env.MIDINERO_APP_DIR ||
  (process.platform === 'win32'
    ? join(
        process.env.LOCALAPPDATA ?? join(app.getPath('home'), 'AppData', 'Local'),
        'midinero',
      )
    : null)
if (appDir) {
  const directory = resolve(appDir)
  mkdirSync(directory, { recursive: true, mode: 0o700 })
  app.setPath('userData', directory)
  app.setAppLogsPath(join(directory, 'logs'))
}

const HERE = dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = join(HERE, '..', '..')

/** How long a stopping backend gets to close its pool before it is killed. */
const STOP_GRACE_MS = 10_000

/**
 * Everything that belongs to one backend process. A switch makes a new one, so
 * no flag set for one backend can hide the failure page of the next (#0426).
 *
 * @typedef {{ path: string | null, url: string, inherited: boolean }} Target
 * @typedef {{ target: Target, child: import('node:child_process').ChildProcess,
 *   origin: string, token: string, exited: boolean, stopping: boolean }} Backend
 */

/** @type {Backend | null} */
let current = null
/** @type {BrowserWindow | null} */
let window = null
/** One sandbox host for the shell, served on each backend's channel (#0403). */
/** @type {SandboxHost | null} */
let sandboxHost = null
/** Set while a switch runs; the menu ignores a second request. */
let switching = false
/** Settles when the running backup ends; a switch waits for it (#0455). */
/** @type {Promise<void> | null} */
let backingUp = null
/** @type {'idle' | 'waiting' | 'ready'} */
let windowsQuit = 'idle'
/** @type {import('./files.js').State} */
let state = { recent: [], last: null, backupFolder: null }

const logPath = join(app.getPath('logs'), 'backend.log')

/** @type {import('node:fs').WriteStream | null} */
let logStream = null

/** One append stream for every backend this shell starts. */
function backendLog() {
  if (!logStream) {
    mkdirSync(dirname(logPath), { recursive: true })
    logStream = createWriteStream(logPath, { flags: 'a' })
  }
  return logStream
}

/** The directory the default database is in, and the dialogs start in. */
function databaseDirectory() {
  return defaultDirectory({
    appDir: process.env.MIDINERO_APP_DIR || null,
    packaged: app.isPackaged,
    userData: app.getPath('userData'),
    repoRoot: REPO_ROOT,
  })
}

/** @param {string} path */
function real(path) {
  try {
    // The native resolver expands Windows short names like Python Path.resolve().
    return realpathSync.native(path)
  } catch {
    return resolve(path)
  }
}

/** @param {string} a @param {string} b */
function samePath(a, b) {
  return real(a) === real(b)
}

/** Where automatic backups go: `backups/` under the application directory. */
function automaticBackups() {
  return process.env.MIDINERO_BACKUP_DIR || backupsRoot(databaseDirectory())
}

function statePath() {
  return join(databaseDirectory(), STATE_FILE)
}

function loadState() {
  try {
    state = parseState(readFileSync(statePath(), 'utf8'))
  } catch {
    state = parseState(null)
  }
}

/** Write the state file atomically; a failed write loses only the recent list. */
function saveState() {
  const path = statePath()
  try {
    mkdirSync(dirname(path), { recursive: true, mode: 0o700 })
    writeFileSync(`${path}.tmp`, `${JSON.stringify(state, null, 2)}\n`, {
      mode: 0o600,
    })
    renameSync(`${path}.tmp`, path)
  } catch {
    // The recent list is a convenience; the switch itself already happened.
  }
}

/** Main-process state the desktop suite reads; never used by the app itself. */
function publish() {
  Object.assign(globalThis, {
    midineroShell: {
      busy: switching || backingUp !== null,
      file: current?.target.path ?? null,
      origin: current?.origin ?? null,
      pid: current?.child.pid ?? null,
    },
  })
}

/**
 * The layout, and the environment every backend command starts from. Each call
 * mints its own token, so no credential outlives the backend it was made for
 * (#0442).
 */
function backendSetup() {
  const layout = backendLayout({
    packaged: app.isPackaged,
    repoRoot: REPO_ROOT,
    resourcesPath: process.resourcesPath,
  })
  const missing = missingPiece(layout, existsSync)
  if (missing) throw new Error(missing)
  const environment = backendEnvironment({
    base: process.env,
    port: 0,
    // Only when packaged: a development launch must keep using the checkout's
    // own directory, which is what `appdir.is_checkout()` already decides.
    appDir: app.isPackaged ? app.getPath('userData') : null,
    staticDir: layout.staticDir,
    java: layout.java,
    decoderDir: layout.decoderDir,
    codexCli: layout.codexCli,
  })
  const token = randomBytes(32).toString('hex')
  environment.MIDINERO_DESKTOP = '1'
  environment.MIDINERO_DESKTOP_TOKEN = token
  // The one folder automatic backups may be written to; no request chooses it.
  environment.MIDINERO_BACKUP_DIR = automaticBackups()
  if (process.platform === 'win32') {
    environment.MIDINERO_DESKTOP_STOP_ON_STDIN_EOF = '1'
  }
  return { layout, environment, token }
}

/**
 * @typedef {{ ok: boolean, reason?: string, message?: string,
 *   transactions?: number | null, newest_transaction?: string | null }} Verdict
 */

/**
 * Run a backend module that prints one JSON verdict line, and read it.
 *
 * @param {string[]} args
 * @param {{ timeout: number, failure: string }} options
 * @returns {Promise<Verdict>}
 */
function runVerdict(args, { timeout, failure }) {
  const { layout, environment } = backendSetup()
  return new Promise((resolveVerdict) => {
    execFile(
      layout.python,
      args,
      { cwd: layout.cwd, env: environment, timeout },
      (_error, stdout) => {
        try {
          resolveVerdict(JSON.parse(String(stdout).trim().split('\n').pop() ?? ''))
        } catch {
          resolveVerdict({ ok: false, message: failure })
        }
      },
    )
  })
}

/**
 * Ask the backend whether a file may be opened, without touching it.
 *
 * @param {string} path
 */
function inspectFile(path) {
  return runVerdict(['-m', 'app.dbfile', 'check', path], {
    timeout: 30_000,
    failure: 'The file could not be checked.',
  })
}

/**
 * The verified copy (#0454): `python -m app.backup`, which never leaves a
 * partial file behind.
 *
 * @param {string} source
 * @param {string} destination
 * @param {boolean} overwrite
 */
function copyDatabase(source, destination, overwrite) {
  return runVerdict(
    ['-m', 'app.backup', source, destination, ...(overwrite ? ['--overwrite'] : [])],
    { timeout: 30 * 60_000, failure: 'The backup could not be written.' },
  )
}

/**
 * @typedef {object} Hold
 * @property {boolean} ok whether the lock is held
 * @property {string} [message] why not
 * @property {() => boolean} holding false once the helper has exited
 * @property {() => Promise<void>} release
 */

/**
 * Take *path*'s lock with `python -m app.dbfile hold`, which keeps it until
 * its stdin closes (#0447). The shell cannot lock a file itself; a holder
 * that dies releases the lock with it, and so does this process dying.
 *
 * @param {string} path
 * @returns {Promise<Hold>}
 */
function holdDatabase(path) {
  const { layout, environment } = backendSetup()
  const child = spawn(layout.python, ['-m', 'app.dbfile', 'hold', path], {
    cwd: layout.cwd,
    env: environment,
    stdio: ['pipe', 'pipe', 'ignore'],
    windowsHide: true,
  })
  // Closing stdin on a helper that already exited is an EPIPE, not a failure.
  child.stdin?.on('error', () => {})
  let exited = false
  /** @type {Promise<void>} */
  const gone = new Promise((resolveGone) => {
    const done = () => {
      exited = true
      resolveGone()
    }
    child.once('close', done)
    child.once('error', done)
  })
  const release = async () => {
    child.stdin?.end()
    const timer = setTimeout(() => child.kill(), STOP_GRACE_MS)
    await gone
    clearTimeout(timer)
  }
  return new Promise((resolveHold) => {
    let settled = false
    /** @param {{ ok: boolean, message?: string }} verdict */
    const answer = (verdict) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      resolveHold({ ...verdict, holding: () => !exited, release })
    }
    const timer = setTimeout(() => {
      child.kill()
      answer({ ok: false, message: 'The file could not be checked.' })
    }, 30_000)
    let output = ''
    child.stdout?.on('data', (chunk) => {
      output += String(chunk)
      const lines = output.split('\n')
      output = lines.pop() ?? ''
      for (const line of lines) {
        try {
          const verdict = JSON.parse(line)
          if (typeof verdict?.ok === 'boolean') return answer(verdict)
        } catch {
          // Not the verdict line.
        }
      }
    })
    void gone.then(() =>
      answer({ ok: false, message: 'The file could not be checked.' }),
    )
  })
}

/**
 * Start a backend on *target*: migrate, read the port, serve, wait for health.
 *
 * Migrating first is not an optimization — `app/schema_version.py` refuses to
 * serve a database that is not at this build's head, so a shell that started
 * the server first would get a loud failure on every launch that has a
 * migration to apply, including the first one.
 *
 * After a restore (*restored*), the migration takes no pre-upgrade backup, since
 * the backup being restored is that copy, and copies no settings (#0456).
 *
 * @param {Target} target
 * @param {{ restored?: boolean }} [options]
 * @returns {Promise<Backend>}
 */
async function startBackend(target, { restored = false } = {}) {
  const { layout, environment, token } = backendSetup()
  // The chosen file always wins over an inherited URL (#0426).
  environment.MIDINERO_DATABASE_URL = target.url
  if (restored) {
    environment.MIDINERO_UPGRADE_BACKUP = '0'
    environment.MIDINERO_SETTINGS_COPY = '0'
  } else if (
    !settingsCopyAllowed({
      path: target.path,
      inherited: target.inherited,
      directory: databaseDirectory(),
      same: samePath,
    })
  ) {
    // Only the launch database may seed the settings file (#0425).
    environment.MIDINERO_SETTINGS_COPY = '0'
  }

  const log = backendLog()

  /**
   * @param {string[]} args
   * @param {{ wait: boolean, channel?: boolean }} options
   * @returns {Promise<import('node:child_process').ChildProcess>}
   */
  const run = (args, { wait, channel = false }) =>
    new Promise((resolveRun, reject) => {
      /** @type {import('node:child_process').StdioOptions} */
      const stdio = [process.platform === 'win32' ? 'pipe' : 'ignore', 'pipe', 'pipe']
      // The sandbox channel, whose other end only this child holds: a socket
      // pair, or on Windows a pipe the backend opens for overlapped I/O (#0403).
      if (channel) stdio.push(process.platform === 'win32' ? 'overlapped' : 'pipe')
      // Its own process group, so shutdown can signal the whole tree rather
      // than one process in it.
      const child = spawn(layout.python, args, {
        cwd: layout.cwd,
        env: environment,
        detached: true,
        stdio,
      })
      let lastError = ''
      child.stdout?.pipe(log, { end: false })
      child.stderr?.pipe(log, { end: false })
      child.stderr?.on('data', (chunk) => {
        const lines = String(chunk).trim().split('\n')
        lastError = lines[lines.length - 1] || lastError
      })
      child.on('error', reject)
      if (wait) {
        child.on('exit', (code) =>
          code === 0
            ? resolveRun(child)
            : reject(
                new Error(
                  `migrations exited with code ${code}${lastError ? `: ${lastError}` : ''}`,
                ),
              ),
        )
      } else {
        resolveRun(child)
      }
    })

  await run(layout.migrateArgs, { wait: true })
  const requestedPort = await new Promise((resolvePort, reject) => {
    execFile(
      layout.python,
      ['-m', 'app.serve', '--desktop-port'],
      { cwd: layout.cwd, env: environment, timeout: 15_000 },
      (error, stdout) => {
        if (error) return reject(new Error('Could not read the desktop port setting.'))
        const value = Number(stdout.trim())
        if (!Number.isInteger(value) || value < 0 || value > 65535) {
          return reject(new Error('The desktop port setting is invalid.'))
        }
        resolvePort(value)
      },
    )
  })
  const port = await choosePort(createServer, requestedPort)
  environment.MIDINERO_PORT = String(port)
  // The local Python sandbox (#0403): only when the harness is installed.
  const sandboxDirectory = harnessDirectory({
    packaged: app.isPackaged,
    repoRoot: REPO_ROOT,
    resourcesPath: process.resourcesPath,
  })
  if (sandboxDirectory) environment.MIDINERO_SANDBOX_CHANNEL_FD = String(CHANNEL_FD)
  const child = await run(layout.serveArgs, {
    wait: false,
    channel: sandboxDirectory !== null,
  })
  /** @type {Backend} */
  const instance = {
    target,
    child,
    origin: backendOrigin(port),
    token,
    exited: false,
    stopping: false,
  }
  child.on('exit', () => {
    instance.exited = true
    if (!instance.stopping && current === instance) {
      showFailure({
        title: 'midinero stopped',
        reason: 'The application backend exited unexpectedly.',
      })
    }
  })
  const channel = child.stdio[CHANNEL_FD]
  if (sandboxDirectory && channel) {
    sandboxHost ??= new SandboxHost({
      electron,
      directory: sandboxDirectory,
      token,
    })
    // A fresh renderer, queue and token for this backend's channel (#0426).
    sandboxHost.reset(token)
    sandboxHost.serve(/** @type {import('node:stream').Duplex} */ (channel))
  }
  try {
    await waitForHealth({
      url: healthUrl(port),
      stopped: () => instance.exited,
      token,
    })
  } catch (error) {
    await stopBackend(instance)
    throw error
  }
  return instance
}

/** @param {import('node:child_process').ChildProcess} child */
function signalStop(child) {
  try {
    if (process.platform === 'win32') {
      // The backend stops on stdin EOF, which lets its lifespan run (#0389).
      child.stdin?.on('error', () => {})
      child.stdin?.end()
    } else if (child.pid) {
      // The negative pid is the process group: `detached: true` made the child
      // a group leader so descendants cannot outlive this.
      process.kill(-child.pid, 'SIGTERM')
    }
  } catch {
    // Already gone, which is the outcome this wanted.
  }
}

/** @param {import('node:child_process').ChildProcess} child */
function killNow(child) {
  try {
    if (process.platform === 'win32' || !child.pid) child.kill()
    else process.kill(-child.pid, 'SIGKILL')
  } catch {
    // Already gone.
  }
}

/**
 * Stop *instance* and wait for it to exit, killing it after a grace period.
 *
 * The wait is what lets its lifespan close the pool, which checkpoints the WAL
 * and removes the `-wal`/`-shm` files, and frees its lock and a fixed port.
 *
 * @param {Backend | null} instance
 * @returns {Promise<void>}
 */
function stopBackend(instance) {
  if (!instance) return Promise.resolve()
  instance.stopping = true
  const { child } = instance
  if (instance.exited || child.exitCode !== null || child.signalCode !== null) {
    return Promise.resolve()
  }
  return new Promise((resolveStop) => {
    const timer = setTimeout(() => {
      backendLog().write('Backend did not exit within the shutdown grace period.\n')
      killNow(child)
    }, STOP_GRACE_MS)
    child.once('exit', () => {
      clearTimeout(timer)
      resolveStop()
    })
    signalStop(child)
  })
}

/** On quit: signal the backend now; the exit handlers cannot wait. */
function stopForQuit() {
  const instance = current
  if (!instance) return
  instance.stopping = true
  if (process.platform === 'win32') instance.child.kill()
  else signalStop(instance.child)
}

/** Let uvicorn finish its lifespan and SQLite checkpoint before Windows exits. */
/** @param {Electron.Event} event */
function stopWindowsBackend(event) {
  if (process.platform !== 'win32' || windowsQuit === 'ready') return
  if (windowsQuit === 'idle' && !current) return
  event.preventDefault()
  if (windowsQuit === 'waiting') return
  windowsQuit = 'waiting'
  void stopBackend(current).then(() => {
    windowsQuit = 'ready'
    app.quit()
  })
}

/**
 * Say what went wrong, in the window, naming where the output went.
 *
 * "It did not start" is not something a user can act on; "here is where it said
 * why" is. Shown in a window rather than a modal box because the failure path
 * must be drivable — see `src/failure.js`.
 *
 * @param {{ title: string, reason: string }} options
 */
function showFailure({ title, reason }) {
  const url = failurePageUrl({ title, reason, logPath })
  if (!window || window.isDestroyed()) createWindow()
  const target = /** @type {BrowserWindow} */ (window)
  target.setTitle(title)
  void target.loadURL(url)
  target.show()
}

/**
 * Report a refused or failed file operation. Not awaited: the switch is over
 * whatever the user does with the box.
 *
 * @param {string} message
 * @param {string} detail
 */
function reportError(message, detail) {
  const options = { type: /** @type {const} */ ('error'), message, detail }
  void (window && !window.isDestroyed()
    ? dialog.showMessageBox(window, options)
    : dialog.showMessageBox(options))
}

/** The one application window. It follows whichever backend is current. */
function createWindow() {
  window = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 960,
    minHeight: 600,
    show: false,
    title: 'midinero',
    webPreferences: { ...WEB_PREFERENCES },
  })
  const windowId = window.webContents.id
  // The origin is read per request: it changes when the backend does (#0426).
  window.webContents.session.webRequest.onBeforeSendHeaders(
    { urls: ['<all_urls>'] },
    (details, callback) => {
      callback({
        requestHeaders: desktopRequestHeaders(details, {
          origin: current?.origin ?? '',
          windowId,
          token: current?.token ?? '',
        }),
      })
    },
  )
  // Nothing the page renders may reach another host, even without the token.
  window.webContents.session.webRequest.onBeforeRequest(
    { urls: ['<all_urls>'] },
    (details, callback) => {
      callback({ cancel: !desktopRequestAllowed(details, current?.origin ?? '') })
    },
  )
  // WebRTC is outside CSP and webRequest; a report's script must not reach a STUN host.
  window.webContents.setWebRTCIPHandlingPolicy('disable_non_proxied_udp')
  // Shown on `ready-to-show` rather than immediately: the alternative is a
  // white rectangle for as long as the first paint takes.
  window.once('ready-to-show', () => window?.show())
  // The page's `<title>` would replace the open file's name on every load.
  window.on('page-title-updated', (event) => event.preventDefault())

  // The agent's web-search citations are the live case: a link to the public
  // internet opened in this window would replace the application with a web
  // page. It goes to the user's browser, and the window keeps the app.
  window.webContents.setWindowOpenHandler(({ url }) => {
    if (isExternalUrl(url, current?.origin ?? '')) void shell.openExternal(url)
    return { action: 'deny' }
  })
  window.webContents.on('will-navigate', (event, url) => {
    if (isExternalUrl(url, current?.origin ?? '')) {
      event.preventDefault()
      void shell.openExternal(url)
    }
  })
  window.on('closed', () => {
    window = null
    // The hidden sandbox window must not keep the app alive (#0403).
    sandboxHost?.discard()
  })
}

/** Load the current backend's origin and name its file in the title. */
async function showCurrent() {
  if (!current) return
  if (!window || window.isDestroyed()) createWindow()
  const target = /** @type {BrowserWindow} */ (window)
  target.setTitle(windowTitle(current.target.path))
  try {
    // A fresh load: with an automatic port, the origin itself has changed.
    await target.loadURL(current.origin)
  } catch {
    // A load replaced by another (a crash's failure page) is not an error here.
  }
}

/**
 * Switch to the database at *path* (#0426).
 *
 * Check it (unless it is being created), stop the current backend and wait for
 * it, then start one on the new file. If that fails, the previous file is
 * opened again and the error is shown.
 *
 * @param {string} path
 * @param {{ creating?: boolean }} [options]
 */
async function switchTo(path, { creating = false } = {}) {
  // A switch waits for a running backup rather than stopping its source.
  while (backingUp) await backingUp
  if (switching || !current) return
  const file = resolve(path)
  if (current.target.path && samePath(file, current.target.path)) return
  if (!creating && insideFolder(real(file), real(automaticBackups()))) {
    // Opening one in place would migrate it forward, and old ones are deleted.
    reportError(
      `“${basename(file)}” is an automatic backup.`,
      'Use File › Restore from Backup… to put it in place of the open database.',
    )
    return
  }
  switching = true
  publish()
  installMenu()
  try {
    if (!creating) {
      const verdict = await inspectFile(file)
      if (!verdict.ok) {
        reportError(
          `“${basename(file)}” could not be opened.`,
          verdict.message ?? 'The file could not be checked.',
        )
        return
      }
    }
    const previous = current
    await stopBackend(previous)
    try {
      current = await startBackend({
        path: file,
        url: databaseUrl(file),
        inherited: false,
      })
    } catch (error) {
      try {
        current = await startBackend(previous.target)
      } catch (restartError) {
        showFailure({
          title: 'midinero could not start',
          reason:
            restartError instanceof Error ? restartError.message : String(restartError),
        })
        return
      }
      await showCurrent()
      reportError(
        `“${basename(file)}” could not be opened.`,
        error instanceof Error ? error.message : String(error),
      )
      return
    }
    state = remember(state, file)
    saveState()
    await showCurrent()
  } finally {
    switching = false
    publish()
    installMenu()
  }
}

/**
 * Show an information box. Not awaited, like `reportError`.
 *
 * @param {string} message
 * @param {string} detail
 */
function reportInfo(message, detail) {
  const options = { type: /** @type {const} */ ('info'), message, detail }
  void (window && !window.isDestroyed()
    ? dialog.showMessageBox(window, options)
    : dialog.showMessageBox(options))
}

/**
 * File › Back Up…: a verified copy of the open database, while it stays open
 * and usable (#0455).
 */
async function backUpDatabase() {
  if (switching || backingUp || !current?.target.path) return
  const database = current.target.path
  const options = {
    title: 'Back Up Database',
    buttonLabel: 'Back Up',
    // The folder used last, unlike New… and Open…: a backup belongs on another
    // disk, and finding it every time discourages backing up (#0452).
    defaultPath: backupDialogPath({
      database,
      folder: state.backupFolder,
      date: new Date(),
      exists: existsSync,
    }),
    filters: [...DATABASE_FILTERS],
  }
  const result = window
    ? await dialog.showSaveDialog(window, options)
    : await dialog.showSaveDialog(options)
  if (result.canceled || !result.filePath) return
  const chosen = resolve(result.filePath)
  const file = withDatabaseExtension(chosen)
  if (
    isDatabaseOrSidecar(chosen, database, samePath) ||
    isDatabaseOrSidecar(file, database, samePath)
  ) {
    reportError(
      `“${basename(file)}” is the open database.`,
      'Choose another name for the backup.',
    )
    return
  }
  // The dialog confirmed Replace only for the name it returned.
  const exists = existsSync(file)
  if (exists && file !== chosen) {
    reportError(`“${basename(file)}” already exists.`, 'Choose another name.')
    return
  }
  /** @type {() => void} */
  let finished = () => {}
  backingUp = new Promise((resolveDone) => {
    finished = resolveDone
  })
  publish()
  installMenu()
  try {
    const verdict = await copyDatabase(database, file, exists)
    if (verdict.ok) {
      state = rememberBackupFolder(state, dirname(file))
      saveState()
      reportInfo(`“${basename(database)}” was backed up.`, `The backup is ${file}.`)
    } else {
      reportError(
        `“${basename(database)}” could not be backed up.`,
        verdict.message ?? 'The backup could not be written.',
      )
    }
  } finally {
    backingUp = null
    finished()
    publish()
    installMenu()
  }
}

/**
 * File › Restore from Backup…: put a backup in place of the open database,
 * keeping the previous file until the restored one is serving (#0456).
 */
async function restoreFromBackup() {
  if (switching || backingUp || !current?.target.path) return
  const previous = current
  const database = /** @type {string} */ (previous.target.path)
  const options = {
    title: 'Restore from Backup',
    buttonLabel: 'Choose',
    defaultPath: restoreDialogDirectory({
      database: real(database),
      root: automaticBackups(),
      exists: existsSync,
    }),
    properties: /** @type {Array<'openFile'>} */ (['openFile']),
    filters: [...DATABASE_FILTERS],
  }
  const result = window
    ? await dialog.showOpenDialog(window, options)
    : await dialog.showOpenDialog(options)
  if (result.canceled || result.filePaths.length === 0) return
  const backup = resolve(result.filePaths[0])
  if (isDatabaseOrSidecar(backup, database, samePath)) {
    reportError(
      `“${basename(backup)}” is the open database.`,
      'Choose a backup of it instead.',
    )
    return
  }
  switching = true
  publish()
  installMenu()
  try {
    const verdict = await inspectFile(backup)
    if (!verdict.ok) {
      reportError(
        `“${basename(backup)}” cannot be restored.`,
        verdict.message ?? 'The file could not be checked.',
      )
      return
    }
    const confirmation = restoreConfirmation({
      database,
      backup,
      modified: statSync(backup).mtime,
      transactions: verdict.transactions,
      newest: verdict.newest_transaction,
    })
    const box = {
      type: /** @type {const} */ ('warning'),
      buttons: ['Restore', 'Cancel'],
      defaultId: 1,
      cancelId: 1,
      ...confirmation,
    }
    const answer = window
      ? await dialog.showMessageBox(window, box)
      : await dialog.showMessageBox(box)
    if (answer.response !== 0) return
    try {
      const outcome = await restoreDatabase({
        path: database,
        backup,
        io: {
          stop: () => stopBackend(previous),
          hold: holdDatabase,
          exists: existsSync,
          makeFolder: mkdtempSync,
          rename: renameSync,
          remove: unlinkSync,
          removeFolder: rmdirSync,
          copy: async (from, to) => {
            const copied = await copyDatabase(from, to, false)
            if (!copied.ok) throw new Error(copied.message ?? 'The copy failed.')
          },
          start: async () => {
            current = await startBackend(previous.target, { restored: true })
          },
          trash: (path) => shell.trashItem(path),
        },
      })
      await showCurrent()
      if (outcome.leftover) {
        reportError(
          `“${basename(database)}” was restored, but the previous file was not moved to the trash.`,
          `It is in “${outcome.leftover}”.`,
        )
      } else {
        reportInfo(
          `“${basename(database)}” was restored.`,
          `It now holds “${basename(backup)}”. The previous file is in the trash.`,
        )
      }
    } catch (error) {
      // The previous file is back in place: reopen it, as a failed switch does.
      try {
        current = await startBackend(previous.target)
      } catch (restartError) {
        showFailure({
          title: 'midinero could not start',
          reason:
            restartError instanceof Error ? restartError.message : String(restartError),
        })
        return
      }
      await showCurrent()
      reportError(
        `“${basename(backup)}” could not be restored.`,
        error instanceof Error ? error.message : String(error),
      )
    }
  } finally {
    switching = false
    publish()
    installMenu()
  }
}

/** File › New…: a new, empty, migrated database at a chosen path. */
async function newDatabase() {
  if (switching) return
  while (backingUp) await backingUp
  const options = {
    title: 'New Database',
    buttonLabel: 'Create',
    // Always the default directory, never the last one used (#0426).
    defaultPath: join(databaseDirectory(), 'Untitled.db'),
    filters: [...DATABASE_FILTERS],
  }
  const result = window
    ? await dialog.showSaveDialog(window, options)
    : await dialog.showSaveDialog(options)
  if (result.canceled || !result.filePath) return
  const chosen = resolve(result.filePath)
  const file = withDatabaseExtension(chosen)
  if (existsSync(file)) {
    // The dialog confirmed Replace only for the name it returned.
    if (file !== chosen) {
      reportError(`“${basename(file)}” already exists.`, 'Choose another name.')
      return
    }
    if (current?.target.path && samePath(file, current.target.path)) {
      reportError(
        `“${basename(file)}” is open now.`,
        'Open another database before replacing this one.',
      )
      return
    }
    // The lock is held from this answer until every file has moved, so no
    // backend can open the file in between (#0447).
    const held = await holdDatabase(file)
    if (!held.ok) {
      await held.release()
      reportError(
        `“${basename(file)}” cannot be replaced.`,
        held.message ?? 'It is open in another copy of midinero.',
      )
      return
    }
    try {
      // To the trash, not deleted, so a mistaken Replace can be undone. The
      // sidecars go too: an old WAL must never replay into the new file.
      await trashDatabase(file, {
        exists: existsSync,
        makeFolder: mkdtempSync,
        rename: (from, to) => {
          if (!held.holding()) throw new Error('Its lock was lost.')
          renameSync(from, to)
        },
        removeFolder: rmdirSync,
        trash: (path) => shell.trashItem(path),
      })
    } catch (error) {
      reportError(
        `“${basename(file)}” cannot be replaced.`,
        error instanceof Error ? error.message : String(error),
      )
      return
    } finally {
      await held.release()
    }
  }
  await switchTo(file, { creating: true })
}

/** File › Open…: an existing database. */
async function openDatabase() {
  if (switching) return
  const options = {
    title: 'Open Database',
    // Always the default directory, never the last one used (#0426).
    defaultPath: databaseDirectory(),
    properties: /** @type {Array<'openFile'>} */ (['openFile']),
    filters: [...DATABASE_FILTERS],
  }
  const result = window
    ? await dialog.showOpenDialog(window, options)
    : await dialog.showOpenDialog(options)
  if (result.canceled || result.filePaths.length === 0) return
  await switchTo(result.filePaths[0])
}

/**
 * The application menu: the platform's own roles, and a File menu that can
 * create, open and reopen database files (#0426).
 *
 * Without a menu, ⌘C/⌘V/⌘Q/⌘W do nothing at all: on macOS those are
 * menu-driven. The roles are Electron's own, so each one is the platform's.
 */
function installMenu() {
  const mac = process.platform === 'darwin'
  const entries = recentEntries(state, existsSync)
  const idle = !switching && !backingUp && Boolean(current?.target.path)
  /** @type {Electron.MenuItemConstructorOptions[]} */
  const recent = [
    ...(entries.length === 0
      ? [{ id: 'file-recent-none', label: 'No Recent Files', enabled: false }]
      : entries.map((entry, index) => ({
          id: `file-recent-${index}`,
          label: entry.label,
          enabled: !entry.missing,
          click: () => void switchTo(entry.path),
        }))),
    { type: /** @type {const} */ ('separator') },
    {
      id: 'file-recent-clear',
      label: 'Clear Menu',
      enabled: entries.length > 0,
      click: () => {
        state = clearRecent(state)
        saveState()
        installMenu()
      },
    },
  ]
  /** @type {Electron.MenuItemConstructorOptions[]} */
  const template = [
    ...(mac ? [{ role: /** @type {const} */ ('appMenu'), label: app.getName() }] : []),
    {
      label: 'File',
      submenu: [
        {
          id: 'file-new',
          label: 'New…',
          accelerator: 'CmdOrCtrl+N',
          click: () => void newDatabase(),
        },
        {
          id: 'file-open',
          label: 'Open…',
          accelerator: 'CmdOrCtrl+O',
          click: () => void openDatabase(),
        },
        { id: 'file-recent', label: 'Open Recent', submenu: recent },
        { type: 'separator' },
        {
          id: 'file-backup',
          label: 'Back Up…',
          enabled: idle,
          click: () => void backUpDatabase(),
        },
        {
          id: 'file-restore',
          label: 'Restore from Backup…',
          enabled: idle,
          click: () => void restoreFromBackup(),
        },
        { type: 'separator' },
        mac ? { role: 'close' } : { role: 'quit' },
      ],
    },
    { role: 'editMenu' },
    { role: 'viewMenu' },
    { role: 'windowMenu' },
  ]
  Menu.setApplicationMenu(Menu.buildFromTemplate(template))
}

/**
 * Two shells on one SQLite file is one writer and one loser, so the second
 * launch does not start a backend at all — it hands the existing window
 * forward.
 */
if (!app.requestSingleInstanceLock()) {
  app.quit()
} else {
  app.on('second-instance', () => {
    if (!window) return
    if (window.isMinimized()) window.restore()
    window.focus()
  })

  app.whenReady().then(async () => {
    loadState()
    installMenu()
    publish()
    try {
      const target = launchDatabase({
        inheritedUrl: process.env.MIDINERO_DATABASE_URL || null,
        state,
        exists: existsSync,
        directory: databaseDirectory(),
      })
      current = await startBackend(target)
      if (target.path) {
        state = remember(state, target.path)
        saveState()
        installMenu()
      }
      publish()
      await showCurrent()
    } catch (error) {
      stopForQuit()
      showFailure({
        title: 'midinero could not start',
        reason: error instanceof Error ? error.message : String(error),
      })
    }
  })

  // Every exit path ends the child: the window closing, Quit, a reload of the
  // shell, and a signal. A backend that outlives the shell holds the file and
  // its WAL, and the next launch contends with a process the user cannot see.
  app.on('window-all-closed', () => app.quit())
  app.on('before-quit', stopWindowsBackend)
  app.on('will-quit', stopForQuit)
  for (const signal of /** @type {const} */ (['SIGINT', 'SIGTERM', 'SIGHUP'])) {
    process.on(signal, () => {
      if (process.platform !== 'win32') stopForQuit()
      app.quit()
    })
  }
}
