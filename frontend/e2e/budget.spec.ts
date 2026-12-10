import { expect, test } from './test'
import { pointOfColor } from './chart-pixels'
for (const width of [1280, 560]) {
  test(`Budget period, labels and exact ledger drill-down at width ${width}`, async ({
    page,
    request,
  }) => {
    const api = process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000'
    const account = await (
      await request.post(`${api}/api/accounts`, {
        data: { name: 'Synthetic Budget checking', kind: 'checking' },
      })
    ).json()
    const label = await (
      await request.post(`${api}/api/labels`, {
        data: { name: 'Household', color: '#0a9396' },
      })
    ).json()
    await request.post(`${api}/api/accounts/${account.id}/ledger`, {
      data: {
        date: new Date().toISOString().slice(0, 10),
        amount: '80.00',
        kind: 'withdrawal',
        payee: 'Synthetic merchant',
        label_id: label.id,
      },
    })
    await request.post(`${api}/api/accounts/${account.id}/ledger`, {
      data: {
        date: new Date().toISOString().slice(0, 10),
        amount: '20.00',
        kind: 'deposit',
        payee: 'Synthetic refund',
        label_id: label.id,
      },
    })
    await page.setViewportSize({ width, height: 850 })
    await page.goto('/budget')
    await expect(page.getByTestId('budget-view')).toBeVisible()
    await expect(page.getByTestId('budget-range-90_days')).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    await expect(page.locator('canvas')).toHaveCount(1)
    await expect(page.getByTestId('budget-note')).toBeVisible()
    await page.getByTestId('choose-budget-labels').click()
    await page.getByTestId(`budget-label-choice-${label.id}`).uncheck()
    await page.getByTestId('confirm-budget-labels').click()
    await expect(page.getByTestId('choose-budget-labels')).toHaveText(
      'Choose labels (0)',
    )
    await expect(page.getByTestId('budget-label-modal')).toBeHidden()
    await page.getByTestId('choose-budget-labels').click()
    await page.getByTestId(`budget-label-choice-${label.id}`).check()
    await page.getByTestId('confirm-budget-labels').click()
    const chart = page.getByTestId('budget-chart')
    const canvas = chart.locator('canvas')
    // The chart animates bars into their new category positions after the label changes.
    await expect(async () => {
      await page.mouse.move(0, 0)
      await canvas.hover({ position: await pointOfColor(canvas, '#0a9396') })
      await expect(chart).toContainText('Actual: $80.00', { timeout: 500 })
    }).toPass({ timeout: 10_000 })
    await page.mouse.move(0, 0)
    await expect(
      page
        .getByTestId('budget-chart')
        .getByText('Actual: $80.00', { exact: false })
        .last(),
    ).toBeHidden()
    await page.screenshot({
      path: test.info().outputPath(`budget-${width}.png`),
      fullPage: true,
    })
    await canvas.click({ position: await pointOfColor(canvas, '#0a9396') })
    await expect(page).toHaveURL(/\/ledger\/search$/)
    await expect(page.getByTestId('budget-search-scope')).toContainText('Household')
    await expect(page.getByTestId('results')).toContainText('Synthetic merchant')
    await expect(page.getByTestId('results')).not.toContainText('Synthetic refund')
    await page.getByTestId('nav-budget').click()
    await expect(page.getByTestId('budget-view')).toBeVisible()
  })
}
