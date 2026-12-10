/**
 * Readiness cannot be won by a listener that took the port in the handoff
 * between `choosePort` closing it and the backend binding it (#0442).
 *
 * The stand-in records every request it is sent, and the real backend then
 * started on the same port checks that nothing recorded is a credential it
 * accepts.
 */
import { spawn, spawnSync } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { createServer as createHttpServer } from 'node:http'
import type { IncomingHttpHeaders } from 'node:http'
import { createServer } from 'node:net'
import { join } from 'node:path'

import { expect, test } from '@playwright/test'

import { backendLayout } from '../src/backend.js'
import {
  BACKEND_HOST,
  CHALLENGE_HEADER,
  backendOrigin,
  choosePort,
  healthUrl,
  readinessProof,
  waitForHealth,
} from '../src/lifecycle.js'
import { TOKEN_HEADER } from '../src/localhost.js'

const token = () => randomBytes(32).toString('hex')

/** An HTTP listener on *port* that answers `/health` with *answer* and records requests. */
async function standIn(
  port: number,
  answer: (headers: IncomingHttpHeaders) => unknown,
) {
  const seen: IncomingHttpHeaders[] = []
  const server = createHttpServer((request, response) => {
    seen.push(request.headers)
    response.setHeader('Content-Type', 'application/json')
    response.end(JSON.stringify(answer(request.headers)))
  })
  await new Promise<void>((resolve) => server.listen(port, BACKEND_HOST, resolve))
  return {
    seen,
    close: () => new Promise<void>((resolve) => server.close(() => resolve())),
  }
}

test('a stand-in that answers health is rejected and never sent the token', async () => {
  const secret = token()
  const port = await choosePort(createServer)
  const previous = token()
  for (const answer of [
    () => ({ status: 'ok' }),
    () => ({ proof: 'f'.repeat(64) }),
    // A proof for this challenge under another backend's token.
    (headers: IncomingHttpHeaders) => ({
      proof: readinessProof(previous, String(headers['x-midinero-desktop-challenge'])),
    }),
  ]) {
    const listener = await standIn(port, answer)
    try {
      await expect(
        waitForHealth({ url: healthUrl(port), token: secret, timeoutMs: 5_000 }),
      ).rejects.toThrow(/other than the backend/)
    } finally {
      await listener.close()
    }
    expect(listener.seen.length).toBeGreaterThan(0)
    for (const headers of listener.seen) {
      expect(headers[TOKEN_HEADER.toLowerCase()]).toBeUndefined()
      expect(JSON.stringify(headers)).not.toContain(secret)
    }
  }
})

test('a replayed proof from an earlier challenge is rejected', async () => {
  const secret = token()
  const port = await choosePort(createServer)
  let first: string | null = null
  const listener = await standIn(port, (headers) => {
    first ??= String(headers['x-midinero-desktop-challenge'])
    return { proof: readinessProof(secret, first) }
  })
  try {
    // The first attempt is answered correctly, so readiness passes once.
    await waitForHealth({ url: healthUrl(port), token: secret, timeoutMs: 5_000 })
    // A second probe carries a new challenge; the stored answer no longer fits.
    await expect(
      waitForHealth({ url: healthUrl(port), token: secret, timeoutMs: 5_000 }),
    ).rejects.toThrow(/other than the backend/)
  } finally {
    await listener.close()
  }
})

test('the real backend proves readiness, and nothing a stand-in saw opens it', async () => {
  const database = process.env.MIDINERO_DESKTOP_TEST_DB ?? ''
  expect(database).toMatch(/\.test\.db$/)
  expect(process.env.MIDINERO_SETTINGS_FILE ?? '').toMatch(/\.test\.json$/)
  const secret = token()
  const port = await choosePort(createServer)

  const listener = await standIn(port, () => ({ status: 'ok' }))
  await expect(
    waitForHealth({ url: healthUrl(port), token: secret, timeoutMs: 5_000 }),
  ).rejects.toThrow(/other than the backend/)
  await listener.close()

  const layout = backendLayout({
    packaged: false,
    repoRoot: join(import.meta.dirname, '..', '..'),
    resourcesPath: '/ignored',
  })
  const environment = {
    ...process.env,
    MIDINERO_DESKTOP: '1',
    MIDINERO_DESKTOP_TOKEN: secret,
    MIDINERO_DESKTOP_STOP_ON_STDIN_EOF: '1',
    MIDINERO_HOST: BACKEND_HOST,
    MIDINERO_PORT: String(port),
  }
  const migration = spawnSync(layout.python, layout.migrateArgs, {
    cwd: layout.cwd,
    env: environment,
    encoding: 'utf8',
  })
  expect(migration.status, migration.stderr).toBe(0)
  const child = spawn(layout.python, layout.serveArgs, {
    cwd: layout.cwd,
    env: environment,
    stdio: ['pipe', 'ignore', 'ignore'],
  })
  try {
    await waitForHealth({
      url: healthUrl(port),
      token: secret,
      stopped: () => child.exitCode !== null,
      timeoutMs: 30_000,
    })
    const accounts = `${backendOrigin(port)}/api/accounts`
    const captured = listener.seen.flatMap((headers) =>
      Object.values(headers).flatMap((value) => value ?? []),
    )
    expect(captured.length).toBeGreaterThan(0)
    for (const value of captured) {
      const response = await fetch(accounts, { headers: { [TOKEN_HEADER]: value } })
      expect(response.status).toBe(403)
    }
    // A challenge is no substitute for the token anywhere but health.
    const challenged = await fetch(accounts, {
      headers: { [CHALLENGE_HEADER]: 'a'.repeat(64) },
    })
    expect(challenged.status).toBe(403)
    const authorised = await fetch(accounts, { headers: { [TOKEN_HEADER]: secret } })
    expect(authorised.status).toBe(200)
  } finally {
    child.stdin.end()
    await expect.poll(() => child.exitCode, { timeout: 15_000 }).not.toBeNull()
  }
})
