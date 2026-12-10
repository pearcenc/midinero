import { expect, test } from './test'

/**
 * E2E for per-occurrence amounts (#0320): override one upcoming occurrence of a
 * monthly bill from the Bills page, see the forecast grid carry the new amount
 * on that date and nowhere else, then enter the current occurrence and see the
 * next pending one — the overridden date — prefill its own amount.
 */

const API = `${process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000'}/api`

function iso(daysFromToday: number): string {
  const d = new Date()
  d.setDate(d.getDate() + daysFromToday)
  return d.toISOString().slice(0, 10)
}

test.describe('occurrence amount overrides', () => {
  test('an override lands on one date and carries into the next pending occurrence', async ({
    page,
    request,
  }) => {
    const account = await request.post(`${API}/accounts`, {
      data: { name: 'Override Checking', kind: 'checking', opening_balance: '5000.00' },
    })
    expect(account.ok()).toBeTruthy()
    const accountId = (await account.json()).id as number
    const payee = await request.post(`${API}/payees`, { data: { name: 'Power Co' } })
    const payeeId = (await payee.json()).id as number
    const created = await request.post(`${API}/recurring`, {
      data: {
        kind: 'bill',
        payee_id: payeeId,
        account_id: accountId,
        amount: '120.00',
        frequency: 'monthly',
        next_date: iso(5),
      },
    })
    expect(created.ok()).toBeTruthy()
    const itemId = (await created.json()).id as number

    // Edit → chooser → Edit individual occurrences.
    await page.goto('/bills')
    const row = page.getByTestId('bills-row').filter({ hasText: 'Power Co' })
    await row.getByTestId('edit-row').click()
    await expect(page.getByTestId('edit-choice-dialog')).toBeVisible()
    await page.getByTestId('edit-occurrences').click()

    const dialog = page.getByTestId('occurrences-dialog')
    await expect(dialog.getByTestId('occurrence-row')).toHaveCount(24)
    const second = (
      await dialog.getByTestId('occurrence-date').nth(1).innerText()
    ).slice(0, 10)
    await dialog.getByTestId(`occurrence-amount-${second}`).fill('180.00')
    await expect(dialog.getByTestId('overridden')).toHaveCount(1)
    await dialog.getByTestId('occurrences-save').click()
    await expect(dialog).toHaveCount(0)

    // The forecast grid shows $180 on that date and the series amount elsewhere.
    await page.goto('/forecast')
    const rows = page.getByTestId(`forecast-row-${itemId}`)
    await expect(rows).not.toHaveCount(0)
    const cells = await rows.evaluateAll((trs) =>
      trs.map((tr) => {
        const tds = tr.querySelectorAll('td')
        return [
          tds[0].textContent?.trim() ?? '',
          tr.querySelector('td.amount')?.textContent?.trim() ?? '',
        ]
      }),
    )
    expect(cells.length).toBeGreaterThan(1)
    for (const [date, amount] of cells) {
      expect(amount).toBe(date === second ? '-$180.00' : '-$120.00')
    }
    expect(cells.some(([date]) => date === second)).toBe(true)

    // Enter the current occurrence at the series amount.
    await page.goto('/bills')
    await row.getByTestId('enter-row').click()
    const enter = page.getByTestId('enter-dialog')
    await expect(enter.getByTestId('enter-amount')).toHaveValue('120.00')
    await enter.getByTestId('enter-record').click()
    await expect(enter).toHaveCount(0)

    // The next pending occurrence is the overridden one and carries its amount.
    await expect(row.getByTestId('due')).toContainText(second)
    await expect(row.getByTestId(`amount-${itemId}`)).toContainText('-$180.00')
    await expect(row.getByTestId(`amount-overridden-${itemId}`)).toBeVisible()
    await row.getByTestId('enter-row').click()
    await expect(page.getByTestId('enter-amount')).toHaveValue('180.00')
  })
})
