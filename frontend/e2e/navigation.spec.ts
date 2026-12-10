import { expect, test } from './test'

import { acceptConfirms } from './helpers'

/**
 * E2E coverage for app shell & navigation: root redirect, the sidebar nav, and
 * the brand link.
 */

test.describe('navigation & shell', () => {
  test('the root path redirects to /accounts', async ({ page }) => {
    await page.goto('/')
    await expect(page).toHaveURL(/\/accounts$/)
    await expect(page.locator('.accounts-view')).toHaveCount(1)
  })

  test('the sidebar brand and nav links route correctly', async ({ page }) => {
    await page.goto('/accounts')
    const sidebar = page.getByTestId('sidebar')

    await sidebar.getByTestId('nav-import').click()
    await expect(page).toHaveURL(/\/import$/)
    await expect(page.locator('.import-view')).toHaveCount(1)

    await sidebar.getByTestId('nav-accounts').click()
    await expect(page).toHaveURL(/\/accounts$/)
    await expect(page.locator('.accounts-view')).toHaveCount(1)

    await sidebar.getByTestId('nav-settings').click()
    await expect(page).toHaveURL(/\/settings$/)
    await expect(page.locator('.settings-view')).toHaveCount(1)
    // Import MS Money now lives on the Settings page, not the sidebar.
    await expect(sidebar.getByTestId('nav-import-money')).toHaveCount(0)

    await sidebar.getByTestId('brand').click()
    await expect(page).toHaveURL(/\/accounts$/)
  })

  test('every view names the requester as Anon Admin, with write controls intact', async ({
    page,
  }) => {
    // Unproxied, there is no tsnsrv identity header, so the request is Anon
    // Admin with full Admin capability (feature #0183). The e2e suite must
    // therefore behave exactly as it did before the role system landed.
    for (const path of [
      '/accounts',
      '/bills',
      '/forecast',
      '/ledger/search',
      '/budget',
      '/chat-history',
      '/import',
      '/import-money',
      '/settings',
    ]) {
      await page.goto(path)
      const name = page.locator('.mn-title-bar').first().getByTestId('identity-name')
      await expect(name).toHaveText('Anon Admin')
      await expect(
        page.locator('.mn-title-bar').first().getByTestId('read-only-badge'),
      ).toHaveCount(0)
    }
    await page.goto('/accounts')
    await expect(page.getByTestId('create-account-form')).toHaveCount(1)
  })

  test('accounts created in the app appear in the sidebar', async ({ page }) => {
    const name = `Sidebar ${Date.now()}`
    await page.goto('/accounts')
    await page.getByTestId('account-name').fill(name)
    await page.getByTestId('create-account').click()

    await expect(page.getByTestId('group-checking').getByText(name)).toHaveCount(1)

    // Clean up.
    acceptConfirms(page)
    await page
      .locator('.account-row', { hasText: name })
      .getByTestId('delete-account')
      .click()
    await expect(page.getByTestId('group-checking').getByText(name)).toHaveCount(0)
  })
})
