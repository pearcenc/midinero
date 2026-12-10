import { expect, test } from './test'

import { acceptConfirms } from './helpers'

/**
 * E2E coverage for the Opening-balance feature (see backend `opening_balance`).
 *
 * Setup requirement: run `make dev` first so the backend (:8000) reaches the
 * configured Postgres and Vite (:5173) proxies /api to it. The test creates a
 * uniquely-named account, edits its Opening-balance field, and asserts the
 * displayed current balance reflects the new value, then deletes the account
 * so the run is idempotent.
 */
test('editing the opening balance updates the current balance', async ({ page }) => {
  const name = `E2E ${Date.now()}`
  await page.goto('/accounts')

  // Create an account through the UI.
  await page.getByTestId('account-name').fill(name)
  await page.getByTestId('account-kind').selectOption('checking')
  await page.getByTestId('create-account').click()

  const row = page.locator('.account-row', { hasText: name })
  const openingInput = row.getByTestId('opening-balance')
  await expect(openingInput).toHaveValue('0')

  // Edit the opening balance; the change handler PATCHes and reloads the row.
  await openingInput.fill('1234.50')
  await openingInput.dispatchEvent('change')
  await expect(row.locator('.acct-balance')).toHaveText('$1,234.50')

  // The running value is persisted server-side; confirm via the reopened page.
  await page.reload()
  await expect(row.locator('.acct-balance')).toHaveText('$1,234.50')

  // Clean up so the test is idempotent across runs.
  acceptConfirms(page)
  await row.getByTestId('delete-account').click()
  await expect(row).toHaveCount(0)
})
