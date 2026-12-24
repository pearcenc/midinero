import { applicationToday, expect, test } from './test'

const API = `${process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000'}/api`

test('the payoff checkbox stays grouped when the credit cards row wraps', async ({
  page,
  request,
}) => {
  for (const name of [
    'Synthetic travel card',
    'Synthetic rewards card',
    'Synthetic cash back card',
  ]) {
    const response = await request.post(`${API}/accounts`, {
      data: { name, kind: 'credit' },
    })
    expect(response.ok()).toBeTruthy()
  }

  await page.setViewportSize({ width: 1280, height: 800 })
  await page.goto('/forecast')
  const creditRow = page.locator('.credit-row')
  const lastCard = creditRow.getByRole('checkbox', { name: 'Synthetic travel card' })
  const payoff = page.getByTestId('credit-payoffs-today')
  const checkbox = payoff.getByRole('checkbox', {
    name: 'Cash net of credit card debt',
  })
  await expect(checkbox).toBeVisible()
  expect(
    Math.abs((await payoff.boundingBox())!.y - (await lastCard.boundingBox())!.y),
  ).toBeLessThan(5)
  const rowBox = (await creditRow.boundingBox())!
  const payoffBox = (await payoff.boundingBox())!
  expect(payoffBox.x + payoffBox.width).toBeCloseTo(rowBox.x + rowBox.width)

  await page.setViewportSize({ width: 560, height: 800 })
  await expect
    .poll(
      async () => (await payoff.boundingBox())!.y - (await lastCard.boundingBox())!.y,
    )
    .toBeGreaterThan(5)
  const parts = await payoff.locator(':scope > *').evaluateAll((elements) =>
    elements.map((element) => {
      const { top, height } = element.getBoundingClientRect()
      return top + height / 2
    }),
  )
  expect(Math.max(...parts) - Math.min(...parts)).toBeLessThan(5)

  const immediate = page.waitForResponse((response) => {
    const url = new URL(response.url())
    return (
      url.pathname === '/api/forecast' &&
      url.searchParams.get('payoffs_today') === 'true'
    )
  })
  await checkbox.check()
  expect((await immediate).ok()).toBeTruthy()
  await expect(checkbox).toBeChecked()
})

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
