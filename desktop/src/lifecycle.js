/**
 * Everything the shell decides, separated from Electron (story #0312).
 *
 * The window is the easy half. The hard half is process ownership — a port
 * nobody else has, a backend that is actually answering before a window loads,
 * and a child that cannot outlive the shell — and each of those is a decision
 * with a wrong answer that is invisible until it costs a write. They live here,
 * as functions over their inputs, so the Playwright suite can check them
 * without launching an application.
 */

import { Buffer } from 'node:buffer'
import { createHmac, randomBytes, timingSafeEqual } from 'node:crypto'

/** Where the backend listens. The perimeter is the loopback interface (#0307). */
export const BACKEND_HOST = '127.0.0.1'

/** How long a first launch may take. It migrates, so it is the slowest there is. */
export const READY_TIMEOUT_MS = 120_000

/** How often readiness is asked. */
export const READY_POLL_MS = 150

/**
 * The window's web preferences, and there is nothing to weigh.
 *
 * The renderer is the existing SPA over HTTP, so it needs no privileged bridge
 * and there is no preload script to give it one: context isolation stays on,
 * node integration stays off, and the sandbox stays on. Declared here rather
 * than inline so the suite can assert them without launching an application —
 * the renderer-side proof (no `require`, no `process`) is in `shell.spec.ts`.
 *
 * @type {Readonly<Electron.WebPreferences>}
 */
export const WEB_PREFERENCES = Object.freeze({
  contextIsolation: true,
  nodeIntegration: false,
  sandbox: true,
})

/**
 * Ask the operating system for a free port by binding one and letting go.
 *
 * A fixed port collides with `make dev` on :8000 and with a second copy of the
 * app. There is a window between the close and the backend's bind in which
 * something else could take it. Nothing portable removes that window, so
 * `waitForHealth` makes the backend prove it holds the token before anything
 * trusts the port (#0442).
 *
 * @param {() => import('node:net').Server} createServer
 * @param {number} requestedPort Zero selects an available port.
 * @returns {Promise<number>}
 */
export function choosePort(createServer, requestedPort = 0) {
  return new Promise((resolve, reject) => {
    const server = createServer()
    server.on('error', reject)
    server.listen(requestedPort, BACKEND_HOST, () => {
      const address = server.address()
      if (address === null || typeof address === 'string') {
        server.close(() => reject(new Error('no port was assigned')))
        return
      }
      const { port } = address
      server.close(() => resolve(port))
    })
  })
}

/**
 * The environment the backend child is given.
 *
 * Every value here is a **default**, not an override: a variable already set in
 * `base` wins, which is what lets the Playwright suite point the shell at a
 * disposable `*.test.db` (#0301) without the shell knowing it is under test.
 * The two that are not negotiable are the host and the port, because the window
 * is about to load exactly that URL.
 *
 * @param {{ base: Record<string, string | undefined>, port: number,
 *           appDir?: string | null, staticDir?: string | null,
 *           java?: string | null, decoderDir?: string | null,
 *           codexCli?: string | null }} options
 * @returns {Record<string, string>}
 */
export function backendEnvironment({
  base,
  port,
  appDir = null,
  staticDir = null,
  java = null,
  decoderDir = null,
  codexCli = null,
}) {
  /** @type {Record<string, string>} */
  const environment = {}
  for (const [key, value] of Object.entries(base)) {
    if (value !== undefined) environment[key] = value
  }
  const fallbacks = {
    MIDINERO_APP_DIR: appDir,
    MIDINERO_STATIC_DIR: staticDir,
    // The bundle's own JRE and its prebuilt, digest-verified decoder (#0313):
    // inside the bundle, so on nobody's PATH.
    MIDINERO_JAVA: java,
    MIDINERO_DECODER_DIR: decoderDir,
    MIDINERO_CODEX_CLI: codexCli,
  }
  for (const [key, value] of Object.entries(fallbacks)) {
    if (value && !environment[key]) environment[key] = value
  }
  environment.MIDINERO_HOST = BACKEND_HOST
  environment.MIDINERO_PORT = String(port)
  return environment
}

/**
 * The origin the window loads, and the only one it is allowed to stay on.
 * @param {number} port
 */
export function backendOrigin(port) {
  return `http://${BACKEND_HOST}:${port}`
}

/** @param {number} port */
export function healthUrl(port) {
  return `${backendOrigin(port)}/health`
}

/** The readiness challenge header; the token itself never goes to `/health`. */
export const CHALLENGE_HEADER = 'X-midinero-Desktop-Challenge'

/** Must match `READY_CONTEXT` in `backend/app/desktop_auth.py`. */
const READY_CONTEXT = 'midinero-desktop-ready:'

/**
 * The answer only a backend holding *token* can give to *challenge* (#0442).
 * @param {string} token
 * @param {string} challenge
 */
export function readinessProof(token, challenge) {
  return createHmac('sha256', token)
    .update(READY_CONTEXT + challenge)
    .digest('hex')
}

/**
 * Whether a `/health` response body proves knowledge of *token*.
 * @param {unknown} body
 * @param {string} token
 * @param {string} challenge
 */
function proves(body, token, challenge) {
  const proof =
    typeof body === 'object' && body !== null && 'proof' in body ? body.proof : null
  if (typeof proof !== 'string') return false
  const expected = Buffer.from(readinessProof(token, challenge))
  const supplied = Buffer.from(proof)
  return supplied.length === expected.length && timingSafeEqual(supplied, expected)
}

/**
 * Wait until `/health` answers, or give up.
 *
 * Migrations run before the server binds and uvicorn binds only after the
 * lifespan's schema check, so an answer means the window can load.
 *
 * With a *token* (every desktop launch), each attempt sends a fresh challenge
 * and readiness needs its HMAC: a process that took the port during the handoff
 * in `choosePort` is never sent the token and cannot pass for the backend
 * (#0442). An answer without a valid proof is rejected at once. Without a token
 * — a test that starts a web-mode backend — any success counts.
 *
 * Rejects rather than resolving false: every caller has to handle the failure,
 * and a boolean invites one that does not.
 *
 * @param {{ url: string, fetchImpl?: typeof fetch, now?: () => number,
 *           sleep?: (ms: number) => Promise<void>, timeoutMs?: number,
 *           stopped?: () => boolean, token?: string }} options
 * @returns {Promise<void>}
 */
export async function waitForHealth({
  url,
  fetchImpl = fetch,
  now = Date.now,
  sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
  timeoutMs = READY_TIMEOUT_MS,
  stopped = () => false,
  token,
}) {
  const deadline = now() + timeoutMs
  for (;;) {
    if (stopped()) throw new Error('the backend exited before it was ready')
    const challenge = randomBytes(32).toString('hex')
    /** @type {Response | null} */
    let response = null
    try {
      response = await fetchImpl(url, {
        headers: token ? { [CHALLENGE_HEADER]: challenge } : {},
        redirect: 'error',
      })
    } catch {
      // Not listening yet. The deadline below is what ends this, not an error
      // from one attempt: a refused connection is the expected state at first.
    }
    if (response?.ok) {
      if (!token) return
      const body = await response.json().catch(() => null)
      if (proves(body, token, challenge)) return
      throw new Error(`a process other than the backend answered ${url}`)
    }
    if (now() >= deadline) {
      throw new Error(`the backend did not answer ${url} within ${timeoutMs} ms`)
    }
    await sleep(READY_POLL_MS)
  }
}

/**
 * Whether a navigation is somewhere other than the app.
 *
 * The live case is the chat agent's web-search citations: a link to the public
 * internet opened *in* the window would replace the application with a web
 * page and give that page the window. Anything not on the backend's own origin
 * belongs in the user's browser.
 *
 * @param {string} target
 * @param {string} origin
 */
export function isExternalUrl(target, origin) {
  let parsed
  try {
    parsed = new URL(target)
  } catch {
    return false
  }
  if (parsed.origin === origin) return false
  return parsed.protocol === 'http:' || parsed.protocol === 'https:'
}
