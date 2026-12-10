/**
 * The host half of the harness, shared by both hosts (#0400, #0401, #0403).
 *
 * Owns one warm worker, times each job, and turns the worker's answer into the
 * one result shape the backend reads. Files cross this boundary as base64
 * because both hosts relay jobs as JSON lines.
 *
 * Timeouts: at `timeout_ms` the interrupt buffer raises KeyboardInterrupt, so
 * the job ends with its partial output. If the interpreter is stuck in code
 * that never checks for it, the worker is terminated `GRACE_MS` later and the
 * next job starts a fresh one.
 */

export const GRACE_MS = 3_000
export const DEFAULT_OUTPUT_CAP = 200_000
export const READY_TIMEOUT_MS = 60_000

/** @param {Uint8Array} bytes */
export function toBase64(bytes) {
  // @ts-ignore — ES2026, present in current V8
  if (typeof bytes.toBase64 === 'function') return bytes.toBase64()
  let binary = ''
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
  }
  return btoa(binary)
}

/** @param {string} text */
export function fromBase64(text) {
  // @ts-ignore — ES2026, present in current V8
  if (typeof Uint8Array.fromBase64 === 'function') return Uint8Array.fromBase64(text)
  const binary = atob(text)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i)
  return bytes
}

/**
 * Normalise a workspace-relative path, or refuse it.
 * @param {string} path
 */
export function workspacePath(path) {
  const parts = []
  for (const part of String(path).split('/')) {
    if (part === '' || part === '.') continue
    if (part === '..') throw new Error(`path escapes the workspace: ${path}`)
    parts.push(part)
  }
  if (!parts.length) throw new Error('empty workspace path')
  return parts.join('/')
}

export class SandboxRunner {
  /** @param {{ workerUrl: URL | string, graceMs?: number }} options */
  constructor({ workerUrl, graceMs = GRACE_MS }) {
    this.workerUrl = workerUrl
    this.graceMs = graceMs
    /** @type {Worker | null} */
    this.worker = null
    /** @type {Promise<any> | null} */
    this.ready = null
    /** @type {Uint8Array | null} */
    this.interrupt = null
    this.versions = null
    this.nextId = 1
    /** @type {Promise<unknown>} */
    this.queue = Promise.resolve()
  }

  /** Start (or reuse) the worker and resolve with its versions. */
  start() {
    if (this.ready) return this.ready
    const worker = new Worker(this.workerUrl, { type: 'module' })
    this.worker = worker
    const shared =
      typeof SharedArrayBuffer === 'function' ? new SharedArrayBuffer(1) : null
    this.interrupt = shared ? new Uint8Array(shared) : null
    this.ready = new Promise((resolve, reject) => {
      const timer = setTimeout(
        () => reject(new Error('the sandbox interpreter did not start in time')),
        READY_TIMEOUT_MS,
      )
      worker.onmessage = (event) => {
        const message = event.data
        if (message.type === 'ready') {
          clearTimeout(timer)
          this.versions = message.versions
          resolve({ ...message.versions, interrupts: shared !== null })
        } else if (message.type === 'fatal') {
          clearTimeout(timer)
          reject(new Error(message.error))
        }
      }
      worker.onerror = (event) => {
        clearTimeout(timer)
        event.preventDefault?.()
        reject(new Error(`sandbox worker failed to start: ${event.message ?? event}`))
      }
    })
    worker.postMessage({ type: 'init', interrupt: shared })
    this.ready.catch(() => this.stop())
    return this.ready
  }

  /** Throw the warm interpreter away; the next job starts a fresh one. */
  stop() {
    this.worker?.terminate()
    this.worker = null
    this.ready = null
  }

  /**
   * Run one job. Jobs are serialised: one at a time per runner.
   * @param {{ files?: Record<string, string>, code?: string | null,
   *   script?: string | null, args?: string[], timeout_ms: number,
   *   output_cap?: number }} job
   */
  run(job) {
    const next = this.queue.then(() => this.runNow(job))
    this.queue = next.catch(() => {})
    return next
  }

  /** @param {Parameters<SandboxRunner['run']>[0]} job */
  async runNow(job) {
    const started = Date.now()
    /** @type {Record<string, Uint8Array>} */
    const files = {}
    for (const [path, data] of Object.entries(job.files ?? {})) {
      files[workspacePath(path)] = fromBase64(data)
    }
    const script = job.script ? workspacePath(job.script) : null
    try {
      await this.start()
    } catch (error) {
      return failure('runtime_error', String(error), started)
    }
    const worker = /** @type {Worker} */ (this.worker)
    const id = this.nextId++
    const timeoutMs = Math.max(1, Number(job.timeout_ms) || 1)
    const partial = { stdout: [], stderr: [] }
    if (this.interrupt) this.interrupt[0] = 0
    return await new Promise((resolve) => {
      let interrupted = false
      const finish = (/** @type {any} */ result) => {
        clearTimeout(soft)
        clearTimeout(hard)
        worker.onmessage = null
        worker.onerror = null
        resolve({ ...result, elapsed_ms: Date.now() - started })
      }
      const soft = setTimeout(() => {
        interrupted = true
        if (this.interrupt) this.interrupt[0] = 2 // SIGINT
      }, timeoutMs)
      const hard = setTimeout(
        () => {
          this.stop()
          const decode = (/** @type {Uint8Array[]} */ chunks) =>
            new TextDecoder().decode(concat(chunks))
          finish({
            status: 'timed_out',
            exit_code: null,
            stdout: decode(partial.stdout),
            stderr:
              decode(partial.stderr) +
              '\nThe job did not stop at its timeout and the interpreter was restarted.\n',
            truncated: true,
            changed: {},
            deleted: [],
          })
        },
        timeoutMs + this.graceMs,
      )
      worker.onmessage = (event) => {
        const message = event.data
        if (message.type === 'output' && partial[message.stream]) {
          partial[message.stream].push(message.data)
        } else if (message.type === 'result' && message.id === id) {
          const changed = Object.fromEntries(
            Object.entries(message.changed).map(([p, b]) => [
              p,
              toBase64(/** @type {Uint8Array} */ (b)),
            ]),
          )
          const timedOut = interrupted || message.interrupted
          finish({
            status: timedOut && message.status === 'completed' ? 'timed_out' : message.status,
            exit_code: message.exit_code,
            stdout: message.stdout,
            stderr: message.stderr,
            truncated: Boolean(message.stdout_truncated || message.stderr_truncated),
            changed,
            deleted: message.deleted,
          })
        } else if (message.type === 'fatal') {
          this.stop()
          finish(failure('runtime_error', message.error, started))
        }
      }
      worker.onerror = (event) => {
        event.preventDefault?.()
        this.stop()
        finish(failure('runtime_error', String(event.message ?? event), started))
      }
      worker.postMessage({
        type: 'run',
        id,
        files,
        code: script ? null : String(job.code ?? ''),
        script,
        args: (job.args ?? []).map(String),
        outputCap: Number(job.output_cap) || DEFAULT_OUTPUT_CAP,
      })
    })
  }
}

/** @param {Uint8Array[]} chunks */
function concat(chunks) {
  const out = new Uint8Array(chunks.reduce((n, c) => n + c.length, 0))
  let offset = 0
  for (const chunk of chunks) {
    out.set(chunk, offset)
    offset += chunk.length
  }
  return out
}

/** @param {string} status @param {string} detail @param {number} started */
function failure(status, detail, started) {
  return {
    status,
    exit_code: null,
    stdout: '',
    stderr: detail,
    truncated: false,
    changed: {},
    deleted: [],
    elapsed_ms: Date.now() - started,
  }
}
