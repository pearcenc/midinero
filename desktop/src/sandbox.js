/**
 * The desktop sandbox host (#0403): the Pyodide harness in a hidden renderer.
 *
 * The backend sends jobs over a private channel — one end of a socket pair (an
 * overlapped pipe on Windows) the shell hands it as file descriptor 3, which
 * nothing else holds — and this
 * module relays each to a hidden window that is never shown. That window:
 *
 * - runs with `sandbox: true`, context isolation, no Node integration, no
 *   preload script, and a session partition of its own;
 * - loads one fixed page from the `midinero-sandbox:` scheme, served from the
 *   harness directory with a `default-src 'none'` content security policy and
 *   cross-origin isolation (so the interrupt buffer works);
 * - has every other request cancelled, and every permission, navigation and
 *   new window denied.
 *
 * The main process calls into the page with `executeJavaScript`; the page
 * never calls out. A renderer that crashes or hangs is destroyed, the job gets
 * a runtime error, and the next job builds a fresh one.
 */

import { readFile } from 'node:fs/promises'
import { existsSync } from 'node:fs'
import { extname, join, normalize, sep } from 'node:path'
import { clearTimeout, setTimeout } from 'node:timers'

export const SCHEME = 'midinero-sandbox'
export const ORIGIN = `${SCHEME}://harness`
export const PARTITION = 'midinero-sandbox'
/** The descriptor the backend reads the channel from (stdio index 3). */
export const CHANNEL_FD = 3
/** Beyond a job's own timeout, how long the renderer gets before it is destroyed. */
export const HARD_DEADLINE_GRACE_MS = 15_000

/** The harness page and the files it may load; nothing else is served. */
const PAGE = `<!doctype html><meta charset="utf-8"><title>sandbox</title><script type="module" src="${ORIGIN}/page.mjs"></script>`
const HARNESS_FILES = new Set(['page.mjs', 'runner.mjs', 'worker.mjs'])

/** The page's content security policy: only itself, its worker and Pyodide. */
export const CONTENT_SECURITY_POLICY = [
  "default-src 'none'",
  "script-src 'self' 'wasm-unsafe-eval'",
  "worker-src 'self'",
  "connect-src 'self'",
  "base-uri 'none'",
  "form-action 'none'",
  "frame-ancestors 'none'",
].join('; ')

/** Every response: the policy above, and the cross-origin isolation headers. */
export const RESPONSE_HEADERS = Object.freeze({
  'Content-Security-Policy': CONTENT_SECURITY_POLICY,
  'Cross-Origin-Opener-Policy': 'same-origin',
  'Cross-Origin-Embedder-Policy': 'require-corp',
  'Cross-Origin-Resource-Policy': 'same-origin',
  'X-Content-Type-Options': 'nosniff',
  'Cache-Control': 'no-store',
})

const TYPES = /** @type {Record<string, string>} */ ({
  '.mjs': 'text/javascript',
  '.js': 'text/javascript',
  '.wasm': 'application/wasm',
  '.json': 'application/json',
  '.zip': 'application/zip',
  '.whl': 'application/zip',
})

/** The privileged-scheme registration, made before the app is ready. */
export const SCHEME_PRIVILEGES = Object.freeze({
  scheme: SCHEME,
  privileges: { standard: true, secure: true, supportFetchAPI: true },
})

/**
 * The window's web preferences. Hidden and unprivileged: the same sandbox as
 * the app window, plus a partition the app window does not share.
 *
 * @type {Readonly<Electron.WebPreferences>}
 */
export const SANDBOX_WEB_PREFERENCES = Object.freeze({
  sandbox: true,
  contextIsolation: true,
  nodeIntegration: false,
  nodeIntegrationInWorker: false,
  webSecurity: true,
  partition: PARTITION,
  spellcheck: false,
  backgroundThrottling: false,
})

/**
 * Where the harness is, or null when its Pyodide files are missing.
 * @param {{ packaged: boolean, repoRoot: string, resourcesPath: string }} options
 */
export function harnessDirectory({ packaged, repoRoot, resourcesPath }) {
  const directory = packaged
    ? join(resourcesPath, 'sandbox')
    : join(repoRoot, 'sandbox')
  return existsSync(join(directory, 'vendor', 'pyodide', 'pyodide.mjs'))
    ? directory
    : null
}

/**
 * The file a `midinero-sandbox:` URL names, or null when it is not one we serve.
 * @param {string} url
 * @param {string} directory
 * @returns {string | null}
 */
export function servedPath(url, directory) {
  let parsed
  try {
    parsed = new URL(url)
  } catch {
    return null
  }
  if (`${parsed.protocol}//${parsed.host}` !== ORIGIN) return null
  const path = decodeURIComponent(parsed.pathname).replace(/^\/+/, '')
  if (path === '' || path === 'index.html') return ''
  if (HARNESS_FILES.has(path)) return join(directory, path)
  if (!path.startsWith('vendor/pyodide/')) return null
  const root = join(directory, 'vendor', 'pyodide') + sep
  const target = normalize(join(directory, path))
  return target.startsWith(root) ? target : null
}

/** Whether a request may leave the hidden renderer at all. */
export function requestAllowed(/** @type {string} */ url) {
  return url.startsWith(`${ORIGIN}/`) || url === ORIGIN
}

/**
 * @param {{ ok: boolean, id: unknown, [key: string]: unknown }} message
 */
export function protocolLine(message) {
  return `midinero ${JSON.stringify(message)}\n`
}

/** @param {string} detail */
function failure(detail, status = 'runtime_error') {
  return {
    status,
    exit_code: null,
    stdout: '',
    stderr: detail,
    truncated: false,
    changed: {},
    deleted: [],
  }
}

/**
 * The host: one hidden window, created on the first job and kept.
 */
export class SandboxHost {
  /**
   * @param {{ electron: typeof import('electron'), directory: string, token: string }} options
   */
  constructor({ electron, directory, token }) {
    this.electron = electron
    this.directory = directory
    this.token = token
    /** @type {Electron.BrowserWindow | null} */
    this.window = null
    /** @type {Promise<Electron.BrowserWindow> | null} */
    this.ready = null
    /** @type {((reason: string) => void) | null} */
    this.abort = null
    this.queue = Promise.resolve()
    this.configured = false
  }

  configureSession() {
    if (this.configured) return
    this.configured = true
    const session = this.electron.session.fromPartition(PARTITION)
    session.protocol.handle(SCHEME, async (request) => {
      const path = servedPath(request.url, this.directory)
      if (path === null) return new globalThis.Response('not found', { status: 404 })
      const body = path === '' ? PAGE : await readFile(path)
      const type = path === '' ? 'text/html; charset=utf-8' : TYPES[extname(path)]
      return new globalThis.Response(body, {
        headers: {
          ...RESPONSE_HEADERS,
          'Content-Type': type ?? 'application/octet-stream',
        },
      })
    })
    // Anything not served by the harness scheme is cancelled.
    session.webRequest.onBeforeRequest((details, callback) => {
      callback({ cancel: !requestAllowed(details.url) })
    })
    session.setPermissionRequestHandler((_wc, _permission, callback) => callback(false))
    session.setPermissionCheckHandler(() => false)
    session.setDevicePermissionHandler?.(() => false)
  }

  /** @returns {Promise<Electron.BrowserWindow>} */
  start() {
    if (this.ready) return this.ready
    this.configureSession()
    const window = new this.electron.BrowserWindow({
      show: false,
      width: 320,
      height: 240,
      webPreferences: { ...SANDBOX_WEB_PREFERENCES },
    })
    this.window = window
    const contents = window.webContents
    contents.setWindowOpenHandler(() => ({ action: 'deny' }))
    contents.on('will-navigate', (event) => event.preventDefault())
    contents.on('will-redirect', (event) => event.preventDefault())
    contents.on('will-attach-webview', (event) => event.preventDefault())
    contents.setWebRTCIPHandlingPolicy('disable_non_proxied_udp')
    contents.on('render-process-gone', (_event, details) => {
      this.abort?.(`the sandbox renderer stopped (${details.reason})`)
      this.discard()
    })
    contents.on('unresponsive', () => {
      this.abort?.('the sandbox renderer stopped responding')
      this.discard()
    })
    this.ready = window
      .loadURL(`${ORIGIN}/index.html`)
      .then(() => window)
      .catch((error) => {
        this.discard()
        throw error
      })
    return this.ready
  }

  /**
   * A new backend replaced the old one (#0426): drop the renderer and any job
   * still queued for the old channel, then serve the new one with `serve`.
   * Requests must now carry the new backend's token (#0442).
   *
   * @param {string} token
   */
  reset(token) {
    this.token = token
    this.abort?.('the backend was replaced')
    this.discard()
    this.queue = Promise.resolve()
  }

  /** Destroy the window; the next job builds a fresh one. */
  discard() {
    const window = this.window
    this.window = null
    this.ready = null
    if (window && !window.isDestroyed()) window.destroy()
  }

  /** @param {string} expression @param {number} deadlineMs */
  async evaluate(expression, deadlineMs) {
    const window = await this.start()
    return await new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        reject(
          new Error('the sandbox renderer did not answer in time and was restarted'),
        )
        this.discard()
      }, deadlineMs)
      this.abort = (reason) => reject(new Error(reason))
      window.webContents
        .executeJavaScript(expression, true)
        .then(resolve, reject)
        .finally(() => {
          clearTimeout(timer)
          this.abort = null
        })
    })
  }

  /** @param {any} request */
  async handle(request) {
    const id = request?.id ?? null
    if (request?.token !== this.token) {
      return {
        id,
        ok: false,
        error: 'the sandbox channel refused an unauthenticated request',
      }
    }
    if (request.type === 'info') {
      const info = await this.evaluate('globalThis.midineroSandbox.info()', 90_000)
      return { id, ok: true, info }
    }
    if (request.type !== 'run') {
      return { id, ok: false, error: `unknown request type: ${request.type}` }
    }
    const job = {
      files: request.files ?? {},
      code: request.code ?? null,
      script: request.script ?? null,
      args: request.args ?? [],
      timeout_ms: Number(request.timeout_ms) || 1,
      output_cap: request.output_cap,
    }
    try {
      const result = await this.evaluate(
        `globalThis.midineroSandbox.run(${JSON.stringify(job)})`,
        job.timeout_ms + HARD_DEADLINE_GRACE_MS,
      )
      return { id, ok: true, result }
    } catch (error) {
      return {
        id,
        ok: true,
        result: failure(error instanceof Error ? error.message : String(error)),
      }
    }
  }

  /**
   * Serve the backend's end of the channel: JSON lines in, `midinero ` lines out,
   * one job at a time.
   * @param {import('node:stream').Duplex} stream
   */
  serve(stream) {
    let buffered = ''
    stream.setEncoding?.('utf8')
    stream.on('error', () => {})
    stream.on('data', (chunk) => {
      buffered += chunk
      let newline
      while ((newline = buffered.indexOf('\n')) >= 0) {
        const line = buffered.slice(0, newline).trim()
        buffered = buffered.slice(newline + 1)
        if (!line) continue
        this.queue = this.queue.then(async () => {
          let request
          try {
            request = JSON.parse(line)
          } catch {
            stream.write(
              protocolLine({ id: null, ok: false, error: 'request is not JSON' }),
            )
            return
          }
          const answer = await this.handle(request).catch((error) => ({
            id: request?.id ?? null,
            ok: false,
            error: String(error),
          }))
          stream.write(protocolLine(answer))
        })
      }
    })
  }
}
