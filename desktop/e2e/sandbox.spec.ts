/// <reference lib="dom" />
/**
 * The local Python sandbox in the real shell (#0403).
 *
 * Jobs travel the production path — backend, the inherited channel, the main
 * process, the hidden renderer, its worker — driven through a test-mode
 * endpoint that calls the same host `run_python` does. The probes run inside
 * the worker, where model-authored code runs, and every way out must fail.
 * Point `MIDINERO_BUNDLE` at a packaged app to run this against the bundle.
 */
import { createRequire } from 'node:module'
import { join } from 'node:path'

import { _electron as electron, expect, test } from '@playwright/test'
import type { ElectronApplication, Page } from '@playwright/test'

import { desktopRequest } from './local-api'

async function launch(): Promise<{
  app: ElectronApplication
  page: Page
  origin: string
}> {
  const app = await electron.launch({
    executablePath:
      process.env.MIDINERO_BUNDLE ||
      (createRequire(import.meta.url)('electron') as string),
    args: process.env.MIDINERO_BUNDLE ? [] : ['.'],
    cwd: join(import.meta.dirname, '..'),
    env: { ...(process.env as Record<string, string>), MIDINERO_TEST_MODE: '1' },
  })
  const page = await app.firstWindow()
  await page.waitForLoadState('domcontentloaded')
  return { app, page, origin: new URL(page.url()).origin }
}

type Result = {
  host: string
  status: string
  exit_code: number | null
  stdout: string
  stderr: string
}

async function runPython(page: Page, origin: string, code: string, timeout = 60) {
  const response = await desktopRequest(
    page,
    'POST',
    `${origin}/test-support/sandbox-run`,
    {
      data: { code, timeout_seconds: timeout },
    },
  )
  const body = (await response.json()) as Result
  expect(response.ok(), JSON.stringify(body)).toBe(true)
  return body
}

/** Python that tries each way out and reports `refused` or `ALLOWED`. */
function probes(origin: string): string {
  const port = new URL(origin).port
  return `
import asyncio, inspect, js, json
from decimal import Decimal
results = {"sum": str(Decimal("0.1") + Decimal("0.2")), "isolated": bool(js.crossOriginIsolated)}

async def probe(name, attempt):
    try:
        value = attempt()
        if inspect.iscoroutine(value) or hasattr(value, "then"):
            value = await value
        results[name] = "ALLOWED"
    except BaseException:
        results[name] = "refused"

async def opened(connection):
    # Opening succeeds only if the open event fires; an error or close fails.
    done = asyncio.get_event_loop().create_future()
    connection.onopen = lambda e: done.done() or done.set_result("open")
    connection.onerror = lambda e: done.done() or done.set_exception(OSError("error"))
    connection.onclose = lambda e: done.done() or done.set_exception(OSError("closed"))
    try:
        return await asyncio.wait_for(done, 5)
    finally:
        connection.close()

await probe("fetch_external", lambda: js.fetch("https://example.com/"))
await probe("fetch_loopback", lambda: js.fetch("http://127.0.0.1:${port}/health"))
await probe("fetch_backend_api", lambda: js.fetch("http://127.0.0.1:${port}/api/chat/sessions"))
await probe("fetch_localhost", lambda: js.fetch("http://localhost:${port}/health"))
await probe("websocket", lambda: opened(js.WebSocket.new("ws://127.0.0.1:${port}/")))
await probe("import_scripts", lambda: js.importScripts("https://example.com/x.js"))
await probe("webrtc", lambda: js.RTCPeerConnection.new())
await probe("open_window", lambda: js.open("https://example.com/"))
await probe("eval", lambda: js.eval("1"))
await probe("event_source", lambda: opened(js.EventSource.new("http://127.0.0.1:${port}/health")))
print(json.dumps(results))
`
}

test('Python runs in the hidden renderer and every way out is refused', async () => {
  const { app, page, origin } = await launch()
  try {
    const tools = await desktopRequest(
      page,
      'GET',
      `${origin}/api/settings/agent-tools`,
    )
    const settings = (await tools.json()) as {
      sandbox_backends: { backend: string; available: boolean; host: string | null }[]
    }
    const pyodide = settings.sandbox_backends.find((row) => row.backend === 'pyodide')
    expect(pyodide).toMatchObject({ available: true, host: 'electron' })

    const result = await runPython(page, origin, probes(origin))
    expect(result.host).toBe('electron')
    expect(result.status, result.stderr).toBe('completed')
    expect(JSON.parse(result.stdout)).toEqual({
      sum: '0.3',
      isolated: true,
      fetch_external: 'refused',
      fetch_loopback: 'refused',
      fetch_backend_api: 'refused',
      fetch_localhost: 'refused',
      websocket: 'refused',
      import_scripts: 'refused',
      webrtc: 'refused',
      open_window: 'refused',
      eval: 'refused',
      event_source: 'refused',
    })

    // The page around the worker: no network, no window, no navigation.
    const page_checks = await app.evaluate(async ({ BrowserWindow, session }, port) => {
      const sandbox = BrowserWindow.getAllWindows().find(
        (w) => w.webContents.session === session.fromPartition('midinero-sandbox'),
      )
      if (!sandbox) throw new Error('no hidden sandbox window')
      const contents = sandbox.webContents
      const before = contents.getURL()
      const checks = await contents.executeJavaScript(`(async () => {
        const out = {}
        out.fetch = await fetch('http://127.0.0.1:${port}/health').then(() => 'ALLOWED', () => 'refused')
        out.open = window.open('https://example.com/') === null ? 'refused' : 'ALLOWED'
        const pc = new RTCPeerConnection({ iceServers: [{ urls: 'stun:127.0.0.1:${port}' }] })
        pc.createDataChannel('x')
        const candidates = []
        pc.onicecandidate = (e) => e.candidate && candidates.push(e.candidate.candidate)
        await pc.setLocalDescription(await pc.createOffer())
        await new Promise((r) => setTimeout(r, 1500))
        pc.close()
        out.webrtc_candidates = candidates.filter((c) => / (host|srflx) /.test(c) && !c.includes('.local')).length
        location.href = 'https://example.com/'
        return out
      })()`)
      await new Promise((resolve) => setTimeout(resolve, 500))
      return {
        ...checks,
        shown: sandbox.isVisible(),
        stayed: contents.getURL() === before,
      }
    }, new URL(origin).port)
    expect(page_checks).toEqual({
      fetch: 'refused',
      open: 'refused',
      webrtc_candidates: 0,
      shown: false,
      stayed: true,
    })

    // The app window cannot see the channel or the harness.
    const appWindow = await page.evaluate(() => ({
      harness: typeof (globalThis as Record<string, unknown>).midineroSandbox,
      require: typeof (globalThis as Record<string, unknown>).require,
      process: typeof (globalThis as Record<string, unknown>).process,
    }))
    expect(appWindow).toEqual({
      harness: 'undefined',
      require: 'undefined',
      process: 'undefined',
    })
  } finally {
    await app.close()
  }
})

test('a renderer killed mid-job fails that job and the next one works', async () => {
  const { app, page, origin } = await launch()
  try {
    await runPython(page, origin, 'print("warm")')
    const pending = runPython(
      page,
      origin,
      'import time\nprint("started", flush=True)\nwhile True: time.sleep(0.01)',
      60,
    )
    await page.waitForTimeout(1500)
    await app.evaluate(({ BrowserWindow, session }) => {
      const sandbox = BrowserWindow.getAllWindows().find(
        (w) => w.webContents.session === session.fromPartition('midinero-sandbox'),
      )
      sandbox?.webContents.forcefullyCrashRenderer()
    })
    const killed = await pending
    expect(killed.status).toBe('runtime_error')
    const after = await runPython(page, origin, 'print("fresh")')
    expect(after.status).toBe('completed')
    expect(after.stdout).toBe('fresh\n')
  } finally {
    await app.close()
  }
})

test('closing the app window quits, hidden sandbox window or not', async () => {
  const { app, page, origin } = await launch()
  await runPython(page, origin, 'print("warm")')
  const windows = await app.evaluate(
    ({ BrowserWindow }) => BrowserWindow.getAllWindows().length,
  )
  expect(windows).toBe(2)
  const closed = app.waitForEvent('close', { timeout: 30_000 })
  await app.evaluate(({ BrowserWindow }) => {
    BrowserWindow.getAllWindows()
      .find((w) => w.isVisible())
      ?.close()
  })
  await closed
})
