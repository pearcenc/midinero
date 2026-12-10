import { expect, test } from './test'

const API = process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000'
test.use({ autoWorkflowHelp: true })

test('keyboard help, independent durable dismissal, and reopening do not change financial records', async ({
  page,
  request,
}, info) => {
  const account = await (
    await request.post(`${API}/api/accounts`, {
      data: {
        name: 'Synthetic workflow bank',
        kind: 'checking',
        opening_balance: '100',
      },
    })
  ).json()
  const payee = await (
    await request.post(`${API}/api/payees`, { data: { name: 'Synthetic utility' } })
  ).json()
  const schedule = await request.post(`${API}/api/recurring`, {
    data: {
      kind: 'bill',
      account_id: account.id,
      payee_id: payee.id,
      amount: '25',
      frequency: 'monthly',
      next_date: '2026-01-15',
    },
  })
  expect(schedule.ok()).toBe(true)
  const beforeAccounts = await (await request.get(`${API}/api/accounts`)).json()
  const beforeRecurring = await (await request.get(`${API}/api/recurring`)).json()
  await page.goto('/bills')
  const bills = page.getByTestId('help-dialog-bills')
  await expect(bills).toBeVisible()
  await expect(bills).toContainText('Utility bill paid on a credit card')
  await expect(bills).toContainText('Expense that never happened')
  await expect(bills).toContainText('Groceries bought in several trips')
  await expect(bills).toContainText('does not erase actual spending')
  await expect(bills).toContainText('automatically deduct a payoff')
  await page.screenshot({ path: info.outputPath('bills-help.png') })
  await page.getByTestId('help-dismiss-bills').click()
  await expect(bills).not.toBeVisible()
  await page.reload()
  await expect(page.getByTestId('bills-view')).toBeVisible()
  await expect(page.getByTestId('help-dialog-bills')).not.toBeVisible()
  await page.getByTestId('help-bills').focus()
  await expect(page.getByRole('tooltip')).toBeVisible()
  await expect(page.getByTestId('help-bills')).toHaveAccessibleDescription(
    /Schedules plan cash/,
  )
  await page.keyboard.press('Enter')
  await expect(
    page.getByRole('dialog', { name: 'Plan cash with scheduled bills' }),
  ).toBeVisible()
  for (let index = 0; index < 5; index += 1) {
    await page.keyboard.press('Tab')
    expect(
      await page
        .getByTestId('help-dialog-bills')
        .evaluate((dialog) => dialog.contains(document.activeElement)),
    ).toBe(true)
  }
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('help-bills')).toBeFocused()
  await page.goto('/forecast')
  await expect(page.getByTestId('help-dialog-forecast')).toBeVisible()
  await page.getByTestId('help-dismiss-forecast').click()
  await page.goto('/bills')
  await page.getByTestId('skip-row').first().click()
  await expect(page.getByTestId('help-dialog-skip')).toBeVisible()
  await page.getByTestId('help-dismiss-skip').click()
  await page.getByTestId('skip-cancel').click()
  expect(await (await request.get(`${API}/api/accounts`)).json()).toEqual(
    beforeAccounts,
  )
  expect(await (await request.get(`${API}/api/recurring`)).json()).toEqual(
    beforeRecurring,
  )
  expect(
    (await (await request.get(`${API}/api/settings/help`)).json()).dismissed,
  ).toEqual(['bills', 'forecast', 'skip'])
})

test('a failed permanent dismissal stays open with an explanation', async ({
  page,
}) => {
  await page.route('**/api/settings/help/bills/dismiss', (route) =>
    route.fulfill({ status: 503, body: 'Unavailable' }),
  )
  await page.goto('/bills')
  await page.getByTestId('help-dismiss-bills').click()
  await expect(page.getByTestId('help-dialog-bills')).toBeVisible()
  await expect(page.getByTestId('help-error')).toContainText(
    'Could not save this dismissal',
  )
  await page.getByTestId('help-close-bills').click()
  await expect(page.getByTestId('help-dialog-bills')).not.toBeVisible()
})
