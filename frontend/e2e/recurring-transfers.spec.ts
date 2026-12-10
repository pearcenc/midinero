import { applicationToday, expect, test } from './test'

const API = `${process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000'}/api`

test('explicitly converts a legacy bill into a paired transfer and enters it once', async ({
  page,
  request,
}) => {
  const source = await (
    await request.post(`${API}/accounts`, {
      data: { name: 'Synthetic checking', kind: 'checking', opening_balance: '1000' },
    })
  ).json()
  const destination = await (
    await request.post(`${API}/accounts`, {
      data: { name: 'Synthetic savings', kind: 'savings', opening_balance: '500' },
    })
  ).json()
  const payee = await (
    await request.post(`${API}/payees`, { data: { name: 'Synthetic transfer' } })
  ).json()
  const today = await applicationToday(request)
  const created = await request.post(`${API}/recurring`, {
    data: {
      kind: 'bill',
      payee_id: payee.id,
      account_id: source.id,
      amount: '234',
      frequency: 'once',
      next_date: today,
    },
  })
  expect(created.ok()).toBeTruthy()
  const item = await created.json()
  expect(item.to_account_id).toBeNull()
  await page.goto('/bills')
  await page.getByTestId('edit-row').click()
  await page.getByTestId('convert-transfer').click()
  await expect(page.getByTestId('payee-input')).toHaveCount(0)
  await page
    .getByTestId('transfer-destination')
    .locator('select')
    .selectOption(String(destination.id))
  await page.getByTestId('save').click()
  await expect(page.getByTestId('row-type')).toHaveText('Transfer')
  await expect(page.locator('.cell.account')).toContainText(
    'Synthetic checking → Synthetic savings',
  )
  await page.goto('/forecast')
  const rows = page.getByTestId('forecast-grid').locator('tbody tr')
  await expect(rows).toHaveCount(2)
  await expect(page.getByTestId('running-balance')).toHaveText([
    '$1,266.00',
    '$1,500.00',
  ])
  await page.getByTestId(`account-${source.id}`).locator('input').uncheck()
  await expect(rows).toHaveCount(1)
  await expect(page.getByTestId('running-balance')).toHaveText('$734.00')
  await rows.first().getByRole('button', { name: 'Hide', exact: true }).click()
  await rows.first().getByRole('button', { name: 'Hide occurrence' }).click()
  await page.getByTestId(`account-${source.id}`).locator('input').check()
  await expect(
    page.getByTestId('forecast-grid').locator('tbody tr.hidden'),
  ).toHaveCount(2)
  await expect(page.getByTestId('running-balance')).toHaveText(['', ''])
  await page.goto('/bills')
  await page.getByTestId('enter-row').click()
  await expect(page.getByTestId('transfer-entry-hint')).toContainText(
    'Synthetic savings',
  )
  await page.getByTestId('enter-record').click()
  await expect(page.getByTestId('enter-dialog')).toHaveCount(0)
  const accounts = await (await request.get(`${API}/accounts`)).json()
  expect(
    Number(accounts.find((a: { id: number }) => a.id === source.id).current_balance),
  ).toBe(766)
  expect(
    Number(
      accounts.find((a: { id: number }) => a.id === destination.id).current_balance,
    ),
  ).toBe(734)
  await page.goto('/forecast')
  await expect(page.getByTestId('forecast-grid')).toHaveText(
    'No projected transactions',
  )
})

test('New transfer opens an account-to-account form with no payee', async ({
  page,
  request,
}) => {
  const source = await (
    await request.post(`${API}/accounts`, {
      data: { name: 'Synthetic checking', kind: 'checking', opening_balance: '1000' },
    })
  ).json()
  const destination = await (
    await request.post(`${API}/accounts`, {
      data: { name: 'Synthetic savings', kind: 'savings', opening_balance: '500' },
    })
  ).json()
  await page.goto('/bills')
  await page.getByTestId('new-transfer').click()
  await expect(
    page.getByRole('heading', { name: 'New transfer', exact: true }),
  ).toBeVisible()
  await expect(page.getByTestId('payee-input')).toHaveCount(0)
  await expect(page.getByTestId('transfer-checkbox')).toHaveCount(0)
  await expect(page.getByTestId('budget-only-checkbox')).toHaveCount(0)
  await page.getByTestId('account-input').first().selectOption(String(source.id))
  await page
    .getByTestId('transfer-destination')
    .locator('select')
    .selectOption(String(destination.id))
  await page.getByTestId('amount-input').fill('234')
  await page.getByTestId('next-date-input').fill('2026-11-01')
  await page.screenshot({ path: test.info().outputPath('new-transfer-form.png') })
  await page.getByTestId('save').click()
  await expect(page.getByTestId('recurring-dialog')).toHaveCount(0)
  await expect(page.getByTestId('row-type')).toHaveText('Transfer')
  const item = (await (await request.get(`${API}/recurring`)).json())[0]
  expect(item.payee_id).toBeNull()
  expect(item.to_account_id).toBe(destination.id)
  expect(await (await request.get(`${API}/payees`)).json()).toEqual([])
  await page.getByTestId('edit-row').click()
  await page.getByTestId('edit-series').click()
  await expect(
    page.getByRole('heading', { name: 'Edit transfer', exact: true }),
  ).toBeVisible()
  await expect(page.getByTestId('payee-input')).toHaveCount(0)
})
