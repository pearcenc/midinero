import { applicationToday, expect, test } from './test'

const API = `${process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000'}/api`

test('overdue rows retain identity and running balances follow selection, hiding and masking', async ({
  page,
  request,
}) => {
  const bank = await (
    await request.post(`${API}/accounts`, {
      data: {
        name: 'Synthetic checking',
        kind: 'checking',
        opening_balance: '0.30',
      },
    })
  ).json()
  const savings = await (
    await request.post(`${API}/accounts`, {
      data: {
        name: 'Synthetic savings',
        kind: 'savings',
        opening_balance: '1.00',
      },
    })
  ).json()
  const payee = await (
    await request.post(`${API}/payees`, { data: { name: 'Synthetic bill' } })
  ).json()
  const today = await applicationToday(request)
  const first = new Date(`${today}T12:00:00Z`)
  first.setUTCDate(first.getUTCDate() - 14)
  const created = await request.post(`${API}/recurring`, {
    data: {
      kind: 'bill',
      payee_id: payee.id,
      account_id: bank.id,
      amount: '0.10',
      frequency: 'weekly',
      next_date: first.toISOString().slice(0, 10),
      remaining_count: 3,
    },
  })
  expect(created.ok()).toBeTruthy()
  let fetches = 0
  page.on('request', (r) => {
    if (new URL(r.url()).pathname === '/api/forecast') fetches++
  })
  await page.goto('/forecast')
  const rows = page.getByTestId('forecast-grid').locator('tbody tr')
  await expect(rows).toHaveCount(3)
  await expect(page.getByTestId('overdue')).toHaveCount(2)
  await expect(rows.first().locator('td').first()).toContainText(today)
  const balances = page.getByTestId('running-balance')
  await expect(balances).toHaveText(['$1.20', '$1.10', '$1.00'])
  const loadedFetches = fetches
  await page.getByTestId(`account-${savings.id}`).locator('input').uncheck()
  await expect(balances).toHaveText(['$0.20', '$0.10', '$0.00'])
  await rows.first().getByRole('button', { name: 'Hide', exact: true }).click()
  await rows.first().getByRole('button', { name: 'Hide occurrence' }).click()
  await expect(balances).toHaveText(['', '$0.20', '$0.10'])
  await rows.first().getByRole('button', { name: 'Show', exact: true }).click()
  await expect(balances).toHaveText(['$0.20', '$0.10', '$0.00'])
  await page.getByTestId('mask-toggle').click()
  await expect(balances).toHaveText(['$X,XXX.XX', '$X,XXX.XX', '$X,XXX.XX'])
  expect(fetches).toBe(loadedFetches)
  await page.screenshot({ path: test.info().outputPath('forecast-balances.png') })
})
