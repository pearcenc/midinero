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
