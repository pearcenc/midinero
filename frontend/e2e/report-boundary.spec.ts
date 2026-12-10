import { createHash } from 'node:crypto'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import type { APIRequestContext, Page } from '@playwright/test'
import { expect, test } from './test'

const canaryDirectory = mkdtempSync(join(tmpdir(), 'midinero-report-boundary-'))
const canaryPath = join(canaryDirectory, 'synthetic.html')
writeFileSync(canaryPath, '<p id="escaped">Synthetic local file</p>')
test.afterAll(() => rmSync(canaryDirectory, { recursive: true, force: true }))

const API = process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000'
const doc = (body: string, head = '') =>
  `<!doctype html><html><head><title>Synthetic boundary</title>${head}</head><body>${body}</body></html>`
async function store(request: APIRequestContext, content: string) {
  const response = await request.post(`${API}/test-support/unreviewed-report`, {
    data: { content },
  })
  expect(response.ok()).toBe(true)
  return response.json() as Promise<{ session_id: number; revision: number }>
}
async function mount(page: Page, session: number, mask = false) {
  await page.goto('/')
  await page.evaluate(
    ({ session, mask }) => {
      const frame = document.createElement('iframe')
      frame.id = 'report-host'
      frame.sandbox.add('allow-scripts', 'allow-modals')
      frame.referrerPolicy = 'no-referrer'
      frame.src = `/api/chat/sessions/${session}/report/revisions/1/frame?channel=synthetic&mask=${mask}`
      document.body.replaceChildren(frame)
    },
    { session, mask },
  )
  return page.frameLocator('#report-host').frameLocator('#report-child')
}
async function networkFromReports(page: Page) {
  const denied: string[] = [],
    runtime: string[] = []
  await page.route('**/*', async (route) => {
    const req = route.request()
    if (req.frame() !== page.mainFrame()) {
      const url = new URL(req.url())
      if (url.pathname.startsWith('/report-runtime/')) runtime.push(url.pathname)
      else if (
        !/^\/api\/chat\/sessions\/\d+\/report\/revisions\/1\/frame$/.test(url.pathname)
      ) {
        denied.push(req.url())
        await route.abort()
        return
      }
    }
    await route.continue()
  })
  return { denied, runtime }
}
test('local runtime renders masked values and charts in an opaque srcdoc', async ({
  page,
  request,
}) => {
  const saved = await store(
    request,
    doc(
      '<span id="amount" data-usd="1234.5"></span><div id="chart" style="width:500px;height:300px"></div><script>mn.chart("#chart",{xAxis:{type:"category",data:["A","B"]},yAxis:{type:"value"},series:[{type:"bar",data:[12,34]}]});</script>',
      '<script src="/report-runtime/echarts.min.js"></script>',
    ),
  )
  const network = await networkFromReports(page)
  const inner = await mount(page, saved.session_id, true)
  await expect(inner.locator('#amount')).toHaveText('$X,XXX.XX')
  await expect(inner.locator('#chart svg')).toBeVisible()
  const isolation = await inner.locator('body').evaluate(() => {
    let parentBlocked = false,
      storageBlocked = false
    try {
      void window.parent.document.body
    } catch {
      parentBlocked = true
    }
    try {
      void window.localStorage
    } catch {
      storageBlocked = true
    }
    return {
      parentBlocked,
      storageBlocked,
      node: typeof (window as unknown as { require?: unknown }).require,
    }
  })
  expect(isolation).toEqual({
    parentBlocked: true,
    storageBlocked: true,
    node: 'undefined',
  })
  expect(network.denied).toEqual([])
  expect(network.runtime).toEqual(
    expect.arrayContaining([
      '/report-runtime/bridge.js',
      '/report-runtime/report.css',
      '/report-runtime/echarts.min.js',
    ]),
  )
  const manifest = await (await request.get('/report-runtime/manifest.json')).json()
  for (const file of manifest.files) {
    expect(file.version).toBeTruthy()
    expect(file.sha256).toMatch(/^[a-f0-9]{64}$/)
    const response = await request.get(file.path)
    expect(
      createHash('sha256')
        .update(await response.body())
        .digest('hex'),
    ).toBe(file.sha256)
  }
  expect((await request.get('/report-runtime/unknown.js')).status()).toBe(404)
})
test('blocks API and external loads with review bypassed', async ({
  page,
  request,
}) => {
  const saved = await store(
    request,
    doc(
      `<img src="https://example.invalid/image"><img src="/api/accounts?image"><iframe src="/api/accounts?frame"></iframe><script>
    fetch('/api/accounts?fetch').catch(()=>{});
    try { new WebSocket('ws://127.0.0.1:18800/probe'); } catch {}
    try { navigator.sendBeacon('/api/accounts?beacon'); } catch {}
    try { new Worker('/api/accounts?worker'); } catch {}
    const s=document.createElement('script');s.src='/api/accounts?script';document.head.append(s);
    document.body.dataset.ran='yes';</script>`,
      '<link rel="stylesheet" href="https://example.invalid/style"><style>body{background:url(https://example.invalid/css)}</style>',
    ),
  )
  const network = await networkFromReports(page)
  const sockets: string[] = []
  page.on('websocket', (socket) => {
    if (!socket.url().includes('?token=')) sockets.push(socket.url())
  })
  const inner = await mount(page, saved.session_id)
  await expect(inner.locator('body')).toHaveAttribute('data-ran', 'yes')
  await page.waitForTimeout(300)
  expect(network.denied).toEqual([])
  expect(sockets).toEqual([])
})
for (const [name, code] of Object.entries({
  api: `location.href='/api/accounts?navigated'`,
  external: `location.href='https://example.invalid/navigation'`,
  file: `location.href=${JSON.stringify(pathToFileURL(canaryPath).href)}`,
  data: `location.href='data:text/html,<p id="escaped">escaped</p>'`,
  top: `try { top.location.href='/api/accounts?top' } catch {}`,
  popup: `window.open('/api/accounts?popup','_blank')`,
  link: `const a=document.createElement('a');a.href='/api/accounts?link';document.body.append(a);a.click()`,
  form: `const f=document.createElement('form');f.action='/api/accounts?form';document.body.append(f);f.submit()`,
  refresh: `const m=document.createElement('meta');m.httpEquiv='refresh';m.content='0;url=/api/accounts?refresh';document.head.append(m)`,
})) {
  test(`blocks ${name} navigation before any network request`, async ({
    page,
    request,
  }) => {
    const saved = await store(
      request,
      doc(
        `<script>document.body.dataset.ran='yes';setTimeout(()=>{${code}},200)</script>`,
      ),
    )
    const network = await networkFromReports(page)
    const inner = await mount(page, saved.session_id)
    await expect(inner.locator('body')).toHaveAttribute('data-ran', 'yes')
    await page.waitForTimeout(500)
    expect(network.denied).toEqual([])
    expect(new URL(page.url()).pathname).not.toContain('/api/')
    expect(page.context().pages()).toHaveLength(1)
    expect(
      page
        .frames()
        .filter((frame) => frame !== page.mainFrame())
        .some(
          (frame) =>
            frame.url().includes('accounts') ||
            frame.url().startsWith('file:') ||
            frame.url().startsWith('data:'),
        ),
    ).toBe(false)
  })
}
