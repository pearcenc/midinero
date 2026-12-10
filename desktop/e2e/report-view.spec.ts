/// <reference lib="dom" />
import { desktopRequest } from './local-api'
import { mkdirSync, readFileSync } from 'node:fs'
import { _electron as electron, expect, test } from '@playwright/test'

const BUNDLE = process.env.MIDINERO_BUNDLE ?? ''
test.skip(
  !BUNDLE,
  'requires the copied package; run scripts/run-bundle-check.sh e2e/report-view.spec.ts',
)

test('packaged report viewer prints, saves HTML, blocks navigation and reopens after restart', async () => {
  const info = test.info()
  const launch = () =>
    electron.launch({
      executablePath: BUNDLE,
      env: { ...(process.env as Record<string, string>), MIDINERO_TEST_MODE: '1' },
    })
  let app = await launch()
  let session = 0
  try {
    const page = await app.firstWindow({ timeout: 120000 })
    await page.waitForLoadState('domcontentloaded')
    const origin = new URL(page.url()).origin
    const content = `<!doctype html><html><head><title>Synthetic packaged report</title><script src="/report-runtime/echarts.min.js"></script></head><body><h1>Packaged report</h1><p id="amount" data-usd="1234.5"></p><div id="chart" style="width:500px;height:250px"></div><script>mn.chart('#chart',{xAxis:{data:['A']},yAxis:{},series:[{type:'bar',data:[80]}]});</script><section class="mn-page-break"><h2>Second page</h2></section></body></html>`
    const response = await desktopRequest(
      page,
      'POST',
      `${origin}/test-support/unreviewed-report`,
      { data: { content } },
    )
    expect(response.ok()).toBe(true)
    session = (await response.json()).session_id
    await page.addInitScript(() => {
      window.print = () => {
        document.body.dataset.printed = 'yes'
      }
    })
    await page.goto(`${origin}/chat-history`)
    await page.getByTestId(`history-report-${session}`).click()
    const inner = () =>
      page.frameLocator('[data-test=report-frame]').frameLocator('#report-child')
    await expect(inner().locator('#chart svg')).toBeVisible()
    await expect(page.getByTestId('report-status')).toHaveText('Rendered')
    await page.getByTestId('report-print').click()
    await expect(inner().locator('body')).toHaveAttribute('data-printed', 'yes')
    await page.getByTestId('mask-toggle').click()
    await expect(inner().locator('#amount')).toHaveText('$X,XXX.XX')
    await expect(page.getByTestId('report-title')).toHaveText(
      'Synthetic packaged report',
    )
    const directory = info.outputPath('downloads')
    mkdirSync(directory, { recursive: true })
    await app.evaluate(({ session }, directory) => {
      const state = globalThis as unknown as {
        reportDownload: { path: string; state: string } | null
      }
      state.reportDownload = null
      session.defaultSession.on('will-download', (_event, item) => {
        const path = `${directory}/${item.getFilename()}`
        item.setSavePath(path)
        item.once('done', (_event, result) => {
          state.reportDownload = { path, state: result }
        })
      })
    }, directory)
    await page.getByTestId('report-download').click()
    await expect
      .poll(() =>
        app.evaluate(
          () =>
            (globalThis as unknown as { reportDownload: { state: string } | null })
              .reportDownload?.state,
        ),
      )
      .toBe('completed')
    const saved = await app.evaluate(
      () =>
        (globalThis as unknown as { reportDownload: { path: string } }).reportDownload
          .path,
    )
    const html = readFileSync(saved, 'utf8')
    expect(html).toContain('sandbox="allow-scripts allow-modals"')
    expect(html).not.toContain('src="/report-runtime/')
    await page.screenshot({ path: info.outputPath('report-view.png') })
    const blocked = await (
      await desktopRequest(page, 'POST', `${origin}/test-support/unreviewed-report`, {
        data: {
          content: content.replace(
            '</body>',
            '<script>setTimeout(()=>{location.href="https://example.invalid/navigation"},800)</script></body>',
          ),
        },
      })
    ).json()
    const escaped: string[] = []
    await page.route('https://example.invalid/**', async (route) => {
      escaped.push(route.request().url())
      await route.abort()
    })
    await app.evaluate(({ shell }) => {
      shell.openExternal = async () => {
        throw new Error('Report escaped to external browser')
      }
    })
    await page.goto(`${origin}/reports/session/${blocked.session_id}`)
    await expect(page.getByTestId('report-blocked')).toBeVisible()
    expect(escaped).toEqual([])
    expect(app.windows()).toHaveLength(1)
    await app.close()
    app = await launch()
    const restarted = await app.firstWindow({ timeout: 120000 })
    await restarted.waitForLoadState('domcontentloaded')
    await restarted.goto(`${new URL(restarted.url()).origin}/chat-history`)
    await restarted.getByTestId(`history-report-${session}`).click()
    const reopened = restarted
      .frameLocator('[data-test=report-frame]')
      .frameLocator('#report-child')
    expect(new URL(restarted.url()).origin).not.toBe(origin)
    // The mask is in-memory (#0424): a relaunch starts unmasked.
    await expect(restarted.getByTestId('mask-toggle')).toHaveAttribute(
      'aria-pressed',
      'false',
    )
    await expect(reopened.locator('#amount')).toHaveText('$1,234.50')
    await expect(reopened.locator('#chart svg')).toBeVisible()
    await expect(restarted.getByTestId('report-status')).toHaveText('Rendered')
  } finally {
    await app.close()
  }
})
