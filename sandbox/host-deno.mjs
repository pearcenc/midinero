/**
 * The Deno host for the Pyodide harness (#0401): the container's and a
 * checkout's local sandbox.
 *
 * The backend spawns this with no permission to reach the network, write
 * files, spawn processes, read the environment, load native code or query the
 * system, and with reading limited to the vendored Pyodide directory — see
 * `backend/app/sandbox_hosts.py` for the exact command. It speaks JSON lines:
 *
 *   in:  {"id": 1, "type": "info"}   or   {"id": 2, "type": "run", ...job}
 *   out: midinero {"id": 1, "ok": true, "info": {...}}
 *
 * Every protocol line starts with `midinero `, so anything else that reaches stdout
 * (a library writing to the console) cannot be mistaken for an answer.
 */

import { SandboxRunner } from './runner.mjs'

const PREFIX = 'midinero '
const encoder = new TextEncoder()
const runner = new SandboxRunner({ workerUrl: new URL('./worker.mjs', import.meta.url) })

// The console is for diagnostics; stdout carries the protocol.
console.log = console.error
console.info = console.error

/** @param {unknown} message */
async function send(message) {
  await Deno.stdout.write(encoder.encode(PREFIX + JSON.stringify(message) + '\n'))
}

/** @param {any} request */
async function handle(request) {
  const id = request?.id ?? null
  try {
    if (request.type === 'info') {
      await send({ id, ok: true, info: await runner.start() })
    } else if (request.type === 'run') {
      await send({ id, ok: true, result: await runner.run(request) })
    } else {
      await send({ id, ok: false, error: `unknown request type: ${request.type}` })
    }
  } catch (error) {
    await send({ id, ok: false, error: String(error) })
  }
}

let buffered = ''
const decoder = new TextDecoder()
for await (const chunk of Deno.stdin.readable) {
  buffered += decoder.decode(chunk, { stream: true })
  let newline
  while ((newline = buffered.indexOf('\n')) >= 0) {
    const line = buffered.slice(0, newline).trim()
    buffered = buffered.slice(newline + 1)
    if (!line) continue
    let request
    try {
      request = JSON.parse(line)
    } catch {
      await send({ id: null, ok: false, error: 'request is not JSON' })
      continue
    }
    // Sequential on purpose: one job at a time per session.
    await handle(request)
  }
}
runner.stop()
