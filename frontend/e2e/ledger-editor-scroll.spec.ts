import { expect, test } from './test'

/**
 * Issue #0038 — the ledger editor's Save/Delete/Cancel action row must stay
 * visible and clickable however small the editor gets on screen. After
 * 1e461f6 removed the drag divider, the editor pane is a fixed-height band
 * (no per-user resizing), so the action row is always on screen. This spec
 * guards that invariant with the densest field set (the Transfer tab: two
 * select columns + Date + Amount) open, where overflow could previously hide
 * the Save button.
 */

const API_BASE = process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000'

for (const height of [600, 850]) {
  test(`ledger labels stay reachable at ${height}px window height`, async ({
    page,
    request,
  }) => {
    const response = await request.post(`${API_BASE}/api/accounts`, {
      data: { name: 'Label test checking', kind: 'checking', opening_balance: '0' },
    })
    expect(response.ok()).toBeTruthy()
    const { id } = await response.json()
    for (let index = 1; index <= 18; index++) {
      const label = await request.post(`${API_BASE}/api/labels`, {
        data: { name: `Label ${String(index).padStart(2, '0')}` },
      })
      expect(label.ok()).toBeTruthy()
    }

    await page.setViewportSize({ width: 960, height })
    await page.goto(`/accounts/${id}`)
    const input = page.getByTestId('ledger-label').getByTestId('label-input')
    await input.click()
    const menu = page.getByTestId('label-options')
    const options = menu.getByTestId('label-option')
    await expect(options).toHaveCount(18)
    const menuBox = (await menu.boundingBox())!
    const inputBox = (await input.boundingBox())!
    expect(menuBox.y).toBeGreaterThanOrEqual(0)
    expect(menuBox.y + menuBox.height).toBeLessThanOrEqual(inputBox.y)

    await menu.hover()
    await page.mouse.wheel(0, 1000)
    await expect
      .poll(() => menu.evaluate((element) => element.scrollTop))
      .toBeGreaterThan(0)
    await options.last().click()
    await expect(input).toHaveValue('Label 18')
    await expect(input).toBeFocused()
    await expect(menu).toBeHidden()

    await input.press('ArrowUp')
    await input.press('ArrowUp')
    await expect(options.nth(16)).toBeInViewport({ ratio: 1 })
    await input.press('Enter')
    await expect(input).toHaveValue('Label 17')
    await expect(menu).toBeHidden()

    await input.fill('Label 03')
    await expect(options).toHaveCount(1)
    await input.press('Escape')
    await expect(menu).toBeHidden()
    await expect(input).toHaveValue('Label 17')

    await page.getByTestId('field-payee').fill('Label test payee')
    await page.getByTestId('field-date').fill('2026-08-15')
    await page.getByTestId('field-amount').fill('5.00')
    await page.getByTestId('save').click()
    const row = page.locator('.lv-row', { hasText: 'Label test payee' })
    await expect(row).toHaveCount(1)
    await row.click()
    await expect(input).toHaveValue('Label 17')

    await page.goto('/bills')
    await page.getByTestId('new-bill').click()
    const billLabel = page.getByTestId('recurring-form').getByTestId('label-input')
    await billLabel.click()
    await options.nth(1).click()
    await expect(billLabel).toHaveValue('Label 02')
  })
}

test.describe('ledger editor scroll guard', () => {
  test('Transfer tab keeps the Save button visible in the fixed-height editor', async ({
    page,
    request,
  }) => {
    // Create a minimal account directly through the API (clean-DB per-test is
    // enforced by the ./test auto-clean fixture), then open its ledger.
    const name = `Ledger Scroll ${Date.now()}`
    const resp = await request.post(`${API_BASE}/api/accounts`, {
      data: { name, kind: 'checking', opening_balance: '0' },
    })
    expect(resp.ok()).toBeTruthy()
    const account = (await resp.json()) as { id: number }

    await page.goto(`/accounts/${account.id}`)
    await expect(page.locator('.ledger-view')).toHaveCount(1)

    // The editor is always visible; switch to the Transfer tab (densest set).
    await page.getByTestId('tab-transfer').click()
    await expect(page.getByTestId('tab-transfer')).toHaveClass(/active/)

    // The fixed editor pane is on screen...
    const pane = page.locator('.editor-pane')
    await expect(pane).toBeVisible()
    expect((await pane.boundingBox())!.height).toBeGreaterThan(0)

    // ...and the Save button stays pinned in the action row, visible/clickable.
    const save = page.getByTestId('save')
    await expect(save).toBeVisible()
    await expect(save).toBeEnabled()
  })
})
