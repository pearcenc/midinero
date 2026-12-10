import { expect, test } from './test'

/**
 * E2E for "click a day on the forecast chart, the grid scrolls to it" (#0246).
 *
 * This is the only test that exercises the real ECharts pixel→date conversion:
 * the unit tests cover `dateAtPixel` against a stubbed geometry, but nothing
 * below this level proves that a click on the live canvas maps to the day the
 * user aimed at. Seeds one account and three weekly bills through the API so
 * the default 90-day span has rows spread across it.
 */

const API = `${process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000'}/api`

function iso(daysFromToday: number): string {
  const d = new Date()
  d.setDate(d.getDate() + daysFromToday)
  return d.toISOString().slice(0, 10)
}

test.describe('forecast chart click', () => {
  test('scrolls the grid to the clicked day', async ({ page, request }) => {
    const account = await request.post(`${API}/accounts`, {
      data: { name: 'Forecast Click', kind: 'checking', opening_balance: '5000.00' },
    })
    expect(account.ok()).toBeTruthy()
    const accountId = (await account.json()).id as number

    const payee = await request.post(`${API}/payees`, { data: { name: 'Weekly Bill' } })
    expect(payee.ok()).toBeTruthy()
    const payeeId = (await payee.json()).id as number

    // Weekly from tomorrow: ~13 rows across the default 90-day span, so the
    // grid is taller than its scroll box and an early/late click differ. The
    // amount is positive — the API signs a bill by its kind.
    const created = await request.post(`${API}/recurring`, {
      data: {
        kind: 'bill',
        payee_id: payeeId,
        account_id: accountId,
        amount: '25.00',
        frequency: 'weekly',
        next_date: iso(1),
      },
    })
    expect(created.ok()).toBeTruthy()

    await page.goto('/forecast')
    const chart = page.getByTestId('forecast-chart')
    await expect(chart).toBeVisible()
    const grid = page.getByTestId('forecast-grid')
    await expect(grid.locator('tbody tr')).not.toHaveCount(0)

    const canvas = chart.locator('canvas').first()
    const box = await canvas.boundingBox()
    expect(box).not.toBeNull()
    if (!box) return

    /** Click the plot at a fraction of its width; return the targeted row's date. */
    async function clickAt(fraction: number): Promise<string> {
      await canvas.click({
        position: { x: box!.width * fraction, y: box!.height / 2 },
      })
      const targeted = grid.locator('tbody tr.targeted')
      await expect(targeted).toHaveCount(1)
      return (await targeted.locator('td').first().innerText()).trim()
    }

    const early = await clickAt(0.1)
    const late = await clickAt(0.9)

    // The mapping is monotonic in x: a click further right lands on a later day.
    expect(early < late).toBe(true)

    // The clicked row is scrolled into the visible part of the scroll box, not
    // left off-screen above or below it.
    const visible = await grid.evaluate((el) => {
      const row = el.querySelector('tbody tr.targeted') as HTMLElement | null
      if (!row) return false
      const top = row.getBoundingClientRect().top - el.getBoundingClientRect().top
      return top >= 0 && top < el.clientHeight
    })
    expect(visible).toBe(true)
  })
})
