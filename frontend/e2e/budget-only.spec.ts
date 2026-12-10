import { expect, test } from './test'

for (const width of [1280, 560]) {
  test(`Budget Only edits, Type sorting and financial isolation at ${width}px`, async ({
    page,
    request,
  }) => {
    const api = process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000'
    const account = await (
      await request.post(`${api}/api/accounts`, {
        data: { name: 'Synthetic allowance checking', kind: 'checking' },
      })
    ).json()
    const payee = await (
      await request.post(`${api}/api/payees`, {
        data: { name: 'Synthetic household allowance' },
      })
    ).json()
    const label = await (
      await request.post(`${api}/api/labels`, { data: { name: 'Household' } })
    ).json()
    const today = (await (await request.get(`${api}/api/budget`)).json())
      .as_of as string
    const past = new Date(`${today}T12:00:00Z`)
    past.setUTCMonth(past.getUTCMonth() - 2)
    const response = await request.post(`${api}/api/recurring`, {
      data: {
        kind: 'bill',
        budget_only: false,
        payee_id: payee.id,
        account_id: account.id,
        amount: '100.00',
        frequency: 'monthly',
        next_date: past.toISOString().slice(0, 10),
        label_id: label.id,
      },
    })
    expect(response.ok()).toBeTruthy()
    const item = await response.json()
    await page.setViewportSize({ width, height: 850 })
    await page.goto('/bills')
    const row = page
      .getByTestId('bills-row')
      .filter({ hasText: 'Synthetic household allowance' })
    await expect(row.getByTestId('row-type')).toHaveText('Bill')
    await row.getByTestId('edit-row').click()
    await page.getByTestId('edit-series').click()
    await page.getByTestId('budget-only-checkbox').check()
    await expect(page.getByTestId('budget-only-warning')).toBeVisible()
    await page.screenshot({ path: test.info().outputPath('budget-only-form.png') })
    await page.getByTestId('save').click()
    await expect(page.getByTestId('recurring-dialog')).toBeHidden()
    await expect(row.getByTestId('row-type')).toHaveText('Budget Only')
    await expect(row.getByTestId('enter-row')).toHaveCount(0)
    await expect(row.getByTestId('due')).not.toContainText('overdue')
    await row.getByTestId('edit-row').click()
    await page.getByTestId('edit-series').click()
    await expect(page.getByTestId('budget-only-checkbox')).toBeChecked()
    await page.getByTestId('cancel').click()
    await page.getByTestId('sort-type').click()
    const saved = await (await request.get(`${api}/api/recurring/${item.id}`)).json()
    expect(saved.budget_only).toBe(true)
    expect(saved.due_date >= today).toBe(true)
    expect(
      (await (await request.get(`${api}/api/accounts/${account.id}`)).json())
        .current_balance,
    ).toBe('0.00')
    const budget = await (await request.get(`${api}/api/budget`)).json()
    expect(budget.outflows.actual).toBe('0.00')
    expect(Number(budget.outflows.planned)).toBeGreaterThan(0)
    await page.screenshot({
      path: test.info().outputPath('budget-only.png'),
      fullPage: true,
    })
  })
}
