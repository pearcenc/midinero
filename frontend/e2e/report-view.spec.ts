import { readFileSync } from 'node:fs'
import { pathToFileURL } from 'node:url'
import { expect, test } from './test'

const API = process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000'
const content = (title = 'Synthetic monthly report', extra = '') =>
  `<!doctype html><html><head><title>${title}</title><script src="/report-runtime/echarts.min.js"></script></head><body><h1>${title}</h1><p id="amount" data-usd="1234.5"></p><div id="chart" style="width:500px;height:250px"></div><script>mn.chart('#chart',{xAxis:{data:['Household','Travel']},yAxis:{},series:[{type:'bar',data:[80,20]}]});</script><section class="mn-page-break"><h2>Second printed page</h2><p>End of synthetic report.</p></section>${extra}</body></html>`

test('viewer reopens from history, selects revisions, masks, prints and downloads offline', async ({
  page,
  request,
  browser,
}, testInfo) => {
  const saved = await (
    await request.post(`${API}/test-support/unreviewed-report`, {
      data: { content: content('First revision') },
    })
  ).json()
  const appended = await request.post(`${API}/test-support/unreviewed-report`, {
    data: { content: content(), session_id: saved.session_id, expected_revision: 1 },
  })
  expect(appended.ok()).toBe(true)
  await page.addInitScript(() => {
    window.print = () => {
      document.body.dataset.printed = 'yes'
    }
  })
  await page.goto('/chat-history')
  await page.getByTestId(`history-session-${saved.session_id}`).click()
  await page.getByTestId('open-session-report').click()
  await expect(page.getByTestId('report-position')).toHaveText('Revision 2 · 2/2')
  await page.getByTestId('chat-toggle').click()
  await page.goto('/chat-history')
  await page.getByTestId(`history-report-${saved.session_id}`).click()
  await expect(page.getByTestId('report-position')).toHaveText('Revision 2 · 2/2')
  const inner = () =>
    page.frameLocator('[data-test=report-frame]').frameLocator('#report-child')
  await expect(inner().locator('#amount')).toHaveText('$1,234.50')
  await expect(inner().locator('#chart svg')).toBeVisible()
  await expect(page.getByTestId('report-status')).toHaveText('Rendered')
  await expect(page.getByTestId('report-title')).toHaveText('Synthetic monthly report')
  await page.getByTestId('report-print').click()
  await expect(inner().locator('body')).toHaveAttribute('data-printed', 'yes')
  await page.getByTestId('report-prev').click()
  await expect(inner().locator('h1')).toHaveText('First revision')
  await expect(page.getByTestId('report-position')).toHaveText('Revision 1 · 1/2')
  await page.getByTestId('report-next').click()
  await expect(inner().locator('h1')).toHaveText('Synthetic monthly report')
  await page.getByTestId('mask-toggle').click()
  await expect(inner().locator('#amount')).toHaveText('$X,XXX.XX')
  await page.getByTestId('report-diagnostics-toggle').click()
  await expect(page.getByTestId('report-drawer')).toContainText(
    'No review findings or render problems.',
  )
  await expect(page.getByTestId('report-title')).toHaveText('Synthetic monthly report')
  const pending = page.waitForEvent('download')
  await page.getByTestId('report-download').click()
  const download = await pending
  expect(download.suggestedFilename()).toBe('synthetic-monthly-report-r2.html')
  const path = testInfo.outputPath(download.suggestedFilename())
  await download.saveAs(path)
  expect(readFileSync(path!, 'utf8')).not.toContain('src="/report-runtime/')
  const context = await browser.newContext({ offline: true })
  const offline = await context.newPage()
  const requests: string[] = []
  offline.on('request', (req) => {
    if (/^https?:/.test(req.url())) requests.push(req.url())
  })
  await offline.addInitScript(() => {
    window.print = () => {
      document.body.dataset.printed = 'yes'
    }
  })
  await offline.goto(pathToFileURL(path!).href)
  const downloaded = offline.frameLocator('#report-child')
  await expect(downloaded.locator('#amount')).toHaveText('$X,XXX.XX')
  await expect(downloaded.locator('#chart svg')).toBeVisible()
  await offline.locator('#print').click()
  await expect(downloaded.locator('body')).toHaveAttribute('data-printed', 'yes')
  expect(requests).toEqual([])
  // Print the exact inner document to PDF; the button relay above proves its target.
  const source = await offline.locator('#report-child').getAttribute('srcdoc')
  const printPage = await context.newPage()
  await printPage.setContent(source!)
  await expect(printPage.locator('#chart svg')).toBeVisible()
  const pdf = await printPage.pdf({
    path: testInfo.outputPath('report.pdf'),
    preferCSSPageSize: true,
    printBackground: true,
  })
  expect(pdf.toString('latin1').match(/\/Type \/Page\b/g)).toHaveLength(2)
  await context.close()
  await page.screenshot({ path: testInfo.outputPath('report-view.png') })
  await page.setViewportSize({ width: 960, height: 600 })
  await expect(page.getByTestId('report-print')).toBeInViewport()
  await expect(page.getByTestId('report-download')).toBeInViewport()
  await page.screenshot({ path: testInfo.outputPath('report-view-minimum-window.png') })
  // The mask is in-memory (#0424): a reload starts unmasked.
  await page.reload()
  await expect(inner().locator('#amount')).toHaveText('$1,234.50')
})

test('viewer reports a blocked inner navigation without sending the request', async ({
  page,
  request,
}) => {
  const saved = await (
    await request.post(`${API}/test-support/unreviewed-report`, {
      data: {
        content: content(
          'Blocked navigation',
          '<script>setTimeout(()=>{location.href="/api/accounts?navigation-canary"},800)</script>',
        ),
      },
    })
  ).json()
  const escaped: string[] = []
  await page.route('**/*navigation-canary*', async (route) => {
    escaped.push(route.request().url())
    await route.abort()
  })
  await page.goto(`/reports/session/${saved.session_id}`)
  await expect(page.getByTestId('report-blocked')).toBeVisible()
  await page.getByTestId('report-diagnostics-toggle').click()
  await expect(page.getByTestId('report-drawer')).toContainText('leave its document')
  expect(escaped).toEqual([])
})

test('a report update from the active chat opens the viewer and posts browser feedback', async ({
  page,
  request,
}) => {
  const saved = await (
    await request.post(`${API}/test-support/unreviewed-report`, {
      data: { content: content() },
    })
  ).json()
  await page.route(
    `**/api/chat/sessions/${saved.session_id}/messages`,
    async (route) => {
      if (route.request().method() !== 'POST') return route.fallback()
      await route.fulfill({
        contentType: 'text/event-stream',
        body: [
          {
            type: 'report_updated',
            session_id: saved.session_id,
            revision: 1,
            title: null,
          },
          { type: 'done', message_id: 100, content: 'Synthetic report saved.' },
        ]
          .map((event) => `data: ${JSON.stringify(event)}\n\n`)
          .join(''),
      })
    },
  )
  await page.goto('/chat-history')
  await page.getByTestId(`history-session-${saved.session_id}`).click()
  await page.getByTestId('chat-input').fill('Open the synthetic report')
  await page.getByTestId('chat-send').click()
  await expect(page).toHaveURL(
    new RegExp(`/reports/session/${saved.session_id}\\?revision=1&render=`),
  )
  await expect(page.getByTestId('report-status')).toHaveText('Rendered')
  await expect
    .poll(
      async () =>
        (
          await (
            await request.get(`${API}/api/chat/sessions/${saved.session_id}/report`)
          ).json()
        ).render_status,
    )
    .toBe('ok')
})

test('downloaded sandbox blocks navigation and outside resources with review bypassed', async ({
  page,
  request,
  browser,
}, info) => {
  const saved = await (
    await request.post(`${API}/test-support/unreviewed-report`, {
      data: {
        content: content(
          'Offline isolation',
          `<button id="escape">Try navigation</button><script>document.getElementById('escape').addEventListener('click',()=>{new Image().src='https://example.invalid/image';fetch('https://example.invalid/fetch').catch(()=>{});location.href='https://example.invalid/navigation';});</script>`,
        ),
      },
    })
  ).json()
  await page.goto(`/reports/session/${saved.session_id}`)
  await expect(page.getByTestId('report-status')).toHaveText('Rendered')
  const pending = page.waitForEvent('download')
  await page.getByTestId('report-download').click()
  const download = await pending
  const path = info.outputPath('offline-isolation.html')
  await download.saveAs(path)
  const context = await browser.newContext()
  try {
    const offline = await context.newPage()
    const escaped: string[] = []
    await offline.route(/^https?:/, async (route) => {
      escaped.push(route.request().url())
      await route.abort()
    })
    await offline.goto(pathToFileURL(path).href)
    await offline.frameLocator('#report-child').locator('#escape').click()
    await offline.waitForTimeout(300)
    expect(escaped).toEqual([])
    expect(offline.frames().some((frame) => /^https?:/.test(frame.url()))).toBe(false)
    expect(context.pages()).toHaveLength(1)
  } finally {
    await context.close()
  }
})

test('a live report advances on new content and keeps the frame on unrelated commits', async ({
  page,
  request,
}) => {
  const created = await request.post(`${API}/test-support/unreviewed-report`, {
    data: { content: content('Live revision one') },
  })
  expect(created.ok()).toBe(true)
  const { session_id } = (await created.json()) as { session_id: number }
  const subscribed = page.waitForResponse('**/api/live-updates')
  await page.goto(`/reports/session/${session_id}`)
  expect((await subscribed).ok()).toBe(true)
  await expect(page.getByTestId('report-status')).toHaveText('Rendered')
  const frame = page.getByTestId('report-frame')
  const original = await frame.getAttribute('src')

  const refreshed = page.waitForResponse(
    (response) =>
      response.request().method() === 'GET' &&
      new URL(response.url()).pathname === `/api/chat/sessions/${session_id}/report`,
  )
  const unrelated = await request.post('/api/labels', { data: { name: 'Live label' } })
  expect(unrelated.ok()).toBe(true)
  await refreshed
  expect(await frame.getAttribute('src')).toBe(original)

  const appended = await request.post(`${API}/test-support/unreviewed-report`, {
    data: {
      content: content('Live revision two'),
      session_id,
      expected_revision: 1,
    },
  })
  expect(appended.ok()).toBe(true)
  await expect(page.getByTestId('report-position')).toHaveText('Revision 2 · 2/2')
  await expect(page.getByTestId('report-title')).toHaveText('Live revision two')
  await expect(page.getByTestId('report-status')).toHaveText('Rendered')
})
