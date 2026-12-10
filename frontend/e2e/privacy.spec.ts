import { expect, test } from './test'

const API = process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000'
const content =
  '<!doctype html><html><head><title>Synthetic privacy</title></head><body><p id="amount" data-usd="1234.5"></p></body></html>'

test('the mask is in-memory: it survives navigation, not a reload, and makes no request', async ({
  page,
  request,
}) => {
  const saved = await (
    await request.post(`${API}/test-support/unreviewed-report`, { data: { content } })
  ).json()
  const reportPath = `/reports/session/${saved.session_id}`
  await page.goto(reportPath)
  const amount = () =>
    page
      .frameLocator('[data-test=report-frame]')
      .frameLocator('#report-child')
      .locator('#amount')
  await expect(amount()).toHaveText('$1,234.50')

  const apiRequests: string[] = []
  page.on('request', (r) => {
    if (r.url().includes('/api/settings')) apiRequests.push(`${r.method()} ${r.url()}`)
  })
  await page.getByTestId('mask-toggle').click()
  await expect(amount()).toHaveText('$X,XXX.XX')
  expect(apiRequests).toEqual([])

  // In-app navigation keeps the mask.
  await page.getByTestId('nav-settings').click()
  await expect(page).toHaveURL(/\/settings/)
  await expect(page.getByTestId('setting-input-mask_amounts')).toHaveCount(0)
  await page.goBack()
  await expect(page.getByTestId('mask-toggle')).toHaveAttribute('aria-pressed', 'true')
  await expect(amount()).toHaveText('$X,XXX.XX')

  // A reload starts unmasked.
  await page.reload()
  await expect(page.getByTestId('mask-toggle')).toHaveAttribute('aria-pressed', 'false')
  await expect(amount()).toHaveText('$1,234.50')
})
