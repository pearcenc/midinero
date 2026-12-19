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

test('an independent client updates the balance while an opening-balance draft stays in place', async ({
  page,
  request,
}) => {
  const created = await request.post('/api/accounts', {
    data: { name: 'Shared checking', kind: 'checking', opening_balance: '10.00' },
  })
  expect(created.ok()).toBe(true)
  const { id } = (await created.json()) as { id: number }
  const subscribed = page.waitForResponse('**/api/live-updates')
  await page.goto('/accounts')
  expect((await subscribed).ok()).toBe(true)
  const row = page.locator('.account-row', { hasText: 'Shared checking' })
  const opening = row.getByTestId('opening-balance')
  await expect(row.locator('.acct-balance')).toHaveText('$10.00')
  await opening.fill('37.50')

  const updated = await request.patch(`/api/accounts/${id}`, {
    data: { opening_balance: '25.00' },
  })
  expect(updated.ok()).toBe(true)
  await expect(row.locator('.acct-balance')).toHaveText('$25.00')
  await expect(opening).toHaveValue('37.50')
  await expect(page).toHaveURL(/\/accounts$/)

  await opening.press('Tab')
  await expect(row.locator('.acct-balance')).toHaveText('$37.50')
})
