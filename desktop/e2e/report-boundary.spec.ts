/// <reference lib="dom" />
import { desktopRequest } from './local-api'
/** The report sandbox against built assets in the real Electron shell (#0369). */
import { createRequire } from 'node:module'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { pathToFileURL } from 'node:url'
import { join } from 'node:path'

import { _electron as electron, expect, test } from '@playwright/test'

test('built report runtime renders while model code cannot escape Electron', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'midinero-electron-report-'))
  const canary = join(directory, 'synthetic.html')
  writeFileSync(canary, '<p id="escaped">Synthetic local file</p>')
  const app = await electron.launch({
    executablePath:
      process.env.MIDINERO_BUNDLE ||
      (createRequire(import.meta.url)('electron') as string),
    args: process.env.MIDINERO_BUNDLE ? [] : ['.'],
    cwd: join(import.meta.dirname, '..'),
    env: { ...(process.env as Record<string, string>), MIDINERO_TEST_MODE: '1' },
  })
  try {
    const page = await app.firstWindow()
    await page.waitForLoadState('domcontentloaded')
    const origin = new URL(page.url()).origin
    await app.evaluate(({ shell }) => {
      const calls: string[] = []
      ;(
        globalThis as unknown as { reportExternalCalls: string[] }
      ).reportExternalCalls = calls
      shell.openExternal = async (url) => {
        calls.push(url)
      }
    })
    const network: string[] = []
    await page.route('**/*', async (route) => {
      const request = route.request()
      const url = new URL(request.url())
      if (
        request.frame() !== page.mainFrame() &&
        !url.pathname.startsWith('/report-runtime/') &&
        !url.pathname.endsWith('/frame')
      ) {
        network.push(request.url())
        await route.abort()
        return
      }
      await route.continue()
    })
    for (const mode of ['render', 'api', 'file']) {
      const content = `<!doctype html><html><head><title>Synthetic report</title><script src="/report-runtime/echarts.min.js"></script></head><body>
      <span id="amount" data-usd="12.34"></span><div id="chart" style="height:300px;width:500px"></div>
      <script>mn.chart('#chart',{xAxis:{data:['A']},yAxis:{},series:[{type:'bar',data:[12]}]});document.body.dataset.ran='yes';
      ${
        mode !== 'render'
          ? `fetch('/api/accounts?fetch').catch(()=>{});new Image().src='https://example.invalid/image';
      try { window.open('https://example.invalid/popup') } catch {}
      try { top.location.href='https://example.invalid/top' } catch {}
      setTimeout(()=>{location.href=${JSON.stringify(mode === 'file' ? pathToFileURL(canary).href : '/api/accounts?navigated')}},200);`
          : ''
      }</script></body></html>`
      const response = await desktopRequest(
        page,
        'POST',
        `${origin}/test-support/unreviewed-report`,
        { data: { content } },
      )
      expect(response.ok()).toBe(true)
      const saved = (await response.json()) as { session_id: number }
      await page.evaluate(
        ({ session }) => {
          const host = document.createElement('iframe')
          host.id = 'report-host'
          host.sandbox.add('allow-scripts', 'allow-modals')
          host.src = `/api/chat/sessions/${session}/report/revisions/1/frame?mask=true&channel=electron`
          document.body.replaceChildren(host)
        },
        { session: saved.session_id },
      )
      const inner = page.frameLocator('#report-host').frameLocator('#report-child')
      await expect(inner.locator('#amount')).toHaveText('$X,XXX.XX')
      await expect(inner.locator('#chart svg')).toBeVisible()
      const privileges = await inner.locator('body').evaluate(() => {
        let blocked = false
        try {
          void window.parent.document.body
        } catch {
          blocked = true
        }
        return {
          blocked,
          node: typeof (window as unknown as { require?: unknown }).require,
        }
      })
      expect(privileges).toEqual({ blocked: true, node: 'undefined' })
      await page.waitForTimeout(500)
      expect(network).toEqual([])
      expect(
        page
          .frames()
          .filter((frame) => frame !== page.mainFrame())
          .some(
            (frame) =>
              frame.url().startsWith('file:') || frame.url().includes('/api/accounts'),
          ),
      ).toBe(false)
      expect(new URL(page.url()).origin).toBe(origin)
      expect(app.windows()).toHaveLength(1)
      expect(
        await app.evaluate(
          () =>
            (globalThis as unknown as { reportExternalCalls: string[] })
              .reportExternalCalls,
        ),
      ).toEqual([])
    }
  } finally {
    await app.close()
    rmSync(directory, { recursive: true, force: true })
  }
})
