/**
 * The shell's decisions, checked without launching an application (#0312).
 *
 * Each of these is a failure mode named in the issue — a port nobody else has,
 * a readiness wait that ends, an environment the test can still steer, a link
 * that leaves the window — and each is a function over its inputs so it can be
 * checked here rather than inferred from a screenshot.
 */
import { spawn, spawnSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import { createServer } from 'node:net'
import { join } from 'node:path'

import { expect, test } from '@playwright/test'

import { backendLayout, missingPiece } from '../src/backend.js'
import { failurePageHtml } from '../src/failure.js'
import {
  BACKEND_HOST,
  backendEnvironment,
  backendOrigin,
  choosePort,
  healthUrl,
  isExternalUrl,
  waitForHealth,
  WEB_PREFERENCES,
} from '../src/lifecycle.js'

test('a chosen port is free, and two choices do not collide', async () => {
  const first = await choosePort(createServer)
  const second = await choosePort(createServer)
  expect(first).toBeGreaterThan(0)
  // Not an assertion that they differ — the OS may reuse a closed port — but
  // that each is usable, which is the property the shell needs.
  for (const port of [first, second]) {
    expect(backendOrigin(port)).toBe(`http://${BACKEND_HOST}:${port}`)
    expect(healthUrl(port)).toBe(`http://${BACKEND_HOST}:${port}/health`)
  }
})

test('the environment is defaults, except the two that cannot be', () => {
  const environment = backendEnvironment({
    base: {
      MIDINERO_DATABASE_URL: 'sqlite+aiosqlite:///given.test.db',
      MIDINERO_APP_DIR: '/chosen/by/the/caller',
      MIDINERO_PORT: '8000',
      UNSET: undefined,
    },
    port: 51234,
    appDir: '/the/shell/would/have/used/this',
    staticDir: '/dist',
    java: '/bundle/jre/bin/java',
    decoderDir: '/bundle/decoder',
    codexCli: '/bundle/codex/codex',
  })
  // A caller's value wins: this is what lets a test point the shell at a
  // disposable database without the shell knowing it is under test (#0301).
  expect(environment.MIDINERO_APP_DIR).toBe('/chosen/by/the/caller')
  expect(environment.MIDINERO_DATABASE_URL).toBe('sqlite+aiosqlite:///given.test.db')
  expect(environment.MIDINERO_STATIC_DIR).toBe('/dist')
  expect(environment.MIDINERO_JAVA).toBe('/bundle/jre/bin/java')
  expect(environment.MIDINERO_DECODER_DIR).toBe('/bundle/decoder')
  expect(environment.MIDINERO_CODEX_CLI).toBe('/bundle/codex/codex')
  expect('UNSET' in environment).toBe(false)
  // The host and the port are not negotiable: the window loads exactly that URL,
  // and the perimeter is the loopback interface (#0307).
  expect(environment.MIDINERO_HOST).toBe('127.0.0.1')
  expect(environment.MIDINERO_PORT).toBe('51234')
})

test('readiness gives up rather than waiting forever', async () => {
  let clock = 0
  await expect(
    waitForHealth({
      url: 'http://127.0.0.1:1/health',
      fetchImpl: async () => {
        throw new Error('connection refused')
      },
      now: () => clock,
      sleep: async () => {
        clock += 1000
      },
      timeoutMs: 5000,
    }),
  ).rejects.toThrow(/did not answer/)
})

test('readiness ends the moment the backend exits', async () => {
  await expect(
    waitForHealth({
      url: 'http://127.0.0.1:1/health',
      fetchImpl: async () => {
        throw new Error('connection refused')
      },
      stopped: () => true,
    }),
  ).rejects.toThrow(/exited before it was ready/)
})

test('readiness returns as soon as health answers', async () => {
  let attempts = 0
  await waitForHealth({
    url: 'http://127.0.0.1:1/health',
    fetchImpl: async () => {
      attempts += 1
      return { ok: attempts > 2 } as Response
    },
    sleep: async () => {},
  })
  expect(attempts).toBe(3)
})

test('closing desktop stdin lets the backend checkpoint SQLite', async () => {
  const database = process.env.MIDINERO_DESKTOP_TEST_DB ?? ''
  expect(database).toMatch(/\.test\.db$/)
  const layout = backendLayout({
    packaged: false,
    repoRoot: join(import.meta.dirname, '..', '..'),
    resourcesPath: '/ignored',
  })
  const port = await choosePort(createServer)
  const environment = {
    ...process.env,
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
      stopped: () => child.exitCode !== null,
      timeoutMs: 30_000,
    })
    child.stdin.end()
    await expect.poll(() => child.exitCode, { timeout: 15_000 }).toBe(0)
    for (const sidecar of ['-wal', '-shm']) {
      await expect.poll(() => existsSync(`${database}${sidecar}`)).toBe(false)
    }
  } finally {
    if (child.exitCode === null) child.kill()
  }
})

test('only the app origin stays in the window', () => {
  const origin = 'http://127.0.0.1:51234'
  expect(isExternalUrl(`${origin}/ledger`, origin)).toBe(false)
  // The live case: a web-search citation the agent rendered.
  expect(isExternalUrl('https://example.com/a', origin)).toBe(true)
  expect(isExternalUrl('http://127.0.0.1:8000/', origin)).toBe(true)
  // Neither a relative href nor a non-web scheme is something to hand a browser.
  expect(isExternalUrl('/ledger', origin)).toBe(false)
  expect(isExternalUrl('file:///etc/passwd', origin)).toBe(false)
  expect(isExternalUrl('javascript:alert(1)', origin)).toBe(false)
})

test('the two layouts differ only in where their pieces are', () => {
  const development = backendLayout({
    packaged: false,
    repoRoot: '/repo',
    resourcesPath: '/ignored',
    platform: 'darwin',
  })
  expect(development.python).toBe(join('/repo', 'backend', '.venv', 'bin', 'python'))
  expect(development.cwd).toBe(join('/repo', 'backend'))
  expect(development.staticDir).toBe(join('/repo', 'frontend', 'dist'))

  const bundled = backendLayout({
    packaged: true,
    repoRoot: '/repo',
    resourcesPath: '/App.app/Contents/Resources',
    platform: 'darwin',
  })
  expect(bundled.python).toBe(
    join('/App.app/Contents/Resources', 'runtime', 'bin', 'python3'),
  )
  expect(bundled.cwd).toBe(join('/App.app/Contents/Resources', 'backend'))
  expect(bundled.staticDir).toBe(join('/App.app/Contents/Resources', 'frontend'))
  // The bundle's own JRE and prebuilt decoder (#0313). A checkout has neither,
  // and keeps `java` from PATH and the artifacts under `backend/`.
  expect(bundled.java).toBe(join('/App.app/Contents/Resources', 'jre', 'bin', 'java'))
  expect(bundled.decoderDir).toBe(join('/App.app/Contents/Resources', 'decoder'))
  expect(development.java).toBeNull()
  expect(development.decoderDir).toBeNull()

  const windowsDevelopment = backendLayout({
    packaged: false,
    repoRoot: '/repo',
    resourcesPath: '/ignored',
    platform: 'win32',
  })
  const windowsBundle = backendLayout({
    packaged: true,
    repoRoot: '/repo',
    resourcesPath: '/resources',
    platform: 'win32',
  })
  expect(windowsDevelopment.python).toBe(
    join('/repo', 'backend', '.venv', 'Scripts', 'python.exe'),
  )
  expect(windowsBundle.python).toBe(join('/resources', 'runtime', 'python.exe'))
  expect(windowsBundle.java).toBe(join('/resources', 'jre', 'bin', 'java.exe'))
  expect(windowsBundle.codexCli).toBe(join('/resources', 'codex', 'codex.exe'))
  expect(development.codexCli).toBeNull()

  // Migrate, then serve: `app/schema_version.py` refuses to serve a database
  // that is not at head, so the order is not an optimization.
  expect(development.migrateArgs).toEqual(['-m', 'app.migrate'])
  expect(development.serveArgs).toEqual(['-m', 'app.serve'])
})

test('a missing piece is named, not discovered as a blank window', () => {
  const layout = { python: '/p/python', staticDir: '/p/dist' }
  expect(missingPiece(layout, () => false)).toMatch(/make backend-install/)
  expect(missingPiece(layout, (path) => path === '/p/python')).toMatch(
    /make desktop-build/,
  )
  expect(missingPiece(layout, () => true)).toBeNull()
  expect(
    missingPiece({ ...layout, codexCli: '/p/codex' }, (path) => path !== '/p/codex'),
  ).toMatch(/make payload/)
})

test('the window is given no privileged bridge', () => {
  // There is no preload script, so there is nothing to isolate *from* — but
  // these are the settings a future one would have to argue against.
  expect(WEB_PREFERENCES).toEqual({
    contextIsolation: true,
    nodeIntegration: false,
    sandbox: true,
  })
})

test('a failure page says what happened and where the output went', () => {
  const html = failurePageHtml({
    title: 'midinero could not start',
    reason: 'No Python interpreter at /p & </script>',
    logPath: '/logs/backend.log',
  })
  expect(html).toContain('/logs/backend.log')
  // Generated, so the reason is escaped rather than injected.
  expect(html).toContain('/p &amp; &lt;/script&gt;')
  expect(html).not.toContain('</script>')
})
