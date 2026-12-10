import { expect, test } from './test'

import { acceptConfirms, dismissConfirms } from './helpers'

/**
 * E2E coverage for the Accounts view and the shared sidebar account list.
 *
 * Every account created here carries a unique (timestamped) name, and each
 * test deletes the account it created, so runs are idempotent. Deleting works
 * because these accounts own no ledger entries (see ledger/import specs for
 * the data-backed account cleanup story). All deletes go through the native
 * confirm dialog, which these tests accept (or dismiss to assert cancellation).
 */

function uniqueName(prefix: string): string {
  return `${prefix} ${Date.now()}`
}

test.describe('accounts view', () => {
  test('creates a checking account that appears in the list and sidebar', async ({
    page,
  }) => {
    const name = uniqueName('Checking')
    await page.goto('/accounts')

    await page.getByTestId('account-name').fill(name)
    await page.getByTestId('account-kind').selectOption('checking')
    await page.getByTestId('create-account').click()

    const row = page.locator('.account-row', { hasText: name })
    await expect(row).toHaveCount(1)
    await expect(row.locator('.acct-balance')).toHaveText('$0.00')

    // Sidebar groups the new account under Checking & Savings.
    await expect(page.getByTestId('group-checking').getByText(name)).toHaveCount(1)
    await expect(page.getByTestId('group-credit').getByText(name)).toHaveCount(0)

    acceptConfirms(page)
    await row.getByTestId('delete-account').click()
    await expect(row).toHaveCount(0)
    await expect(page.getByTestId('group-checking').getByText(name)).toHaveCount(0)
  })

  test('savings accounts appear under Checking & Savings; credit under Credit Cards', async ({
    page,
  }) => {
    const savings = uniqueName('Savings')
    const credit = uniqueName('Credit')
    await page.goto('/accounts')

    await page.getByTestId('account-name').fill(savings)
    await page.getByTestId('account-kind').selectOption('savings')
    await page.getByTestId('create-account').click()
    let row = page.locator('.account-row', { hasText: savings })
    await expect(row).toHaveCount(1)
    await expect(page.getByTestId('group-checking').getByText(savings)).toHaveCount(1)

    await page.getByTestId('account-name').fill(credit)
    await page.getByTestId('account-kind').selectOption('credit')
    await page.getByTestId('create-account').click()
    row = page.locator('.account-row', { hasText: credit })
    await expect(row).toHaveCount(1)
    await expect(page.getByTestId('group-credit').getByText(credit)).toHaveCount(1)
    await expect(page.getByTestId('group-checking').getByText(credit)).toHaveCount(0)

    // Tidy up.
    acceptConfirms(page)
    await page
      .locator('.account-row', { hasText: savings })
      .getByTestId('delete-account')
      .click()
    await page
      .locator('.account-row', { hasText: credit })
      .getByTestId('delete-account')
      .click()
    await expect(page.locator('.account-row', { hasText: savings })).toHaveCount(0)
    await expect(page.locator('.account-row', { hasText: credit })).toHaveCount(0)
  })

  test('statement-cycle day selects show every day in full and fit the column (#0441)', async ({
    page,
  }) => {
    const credit = uniqueName('Cycle')
    await page.goto('/accounts')
    await page.getByTestId('account-name').fill(credit)
    await page.getByTestId('account-kind').selectOption('credit')
    await page.getByTestId('create-account').click()
    const row = page.locator('.account-row', { hasText: credit })
    await expect(row).toHaveCount(1)

    // Each option's rendered text width must fit between the select's padding,
    // which is where the arrow is drawn, so no day is clipped. Measure with the
    // web font, not its fallback.
    await page.evaluate(() => document.fonts.ready)
    for (const select of await row.locator('select.cycle-input').all()) {
      const fit = await select.evaluate((el: HTMLSelectElement) => {
        const style = getComputedStyle(el)
        const ctx = document.createElement('canvas').getContext('2d')!
        ctx.font = style.font
        const room =
          el.clientWidth -
          parseFloat(style.paddingLeft) -
          parseFloat(style.paddingRight)
        const widest = Math.max(
          ...Array.from(el.options, (o) => ctx.measureText(o.text.trim()).width),
        )
        return { room, widest, options: el.options.length }
      })
      expect(fit.options).toBe(32)
      expect(fit.widest).toBeGreaterThan(0)
      expect(fit.room).toBeGreaterThanOrEqual(fit.widest)
    }

    // Both labelled selects sit on one line inside the cycle cell.
    const cell = await row.locator('.acct-cycle').boundingBox()
    const labels = await Promise.all(
      (await row.locator('.cycle-label').all()).map((l) => l.boundingBox()),
    )
    expect(cell).not.toBeNull()
    expect(labels).toHaveLength(2)
    const [close, due] = labels as NonNullable<(typeof labels)[number]>[]
    expect(close.y).toBe(due.y)
    expect(close.x + close.width).toBeLessThanOrEqual(due.x)
    expect(due.x + due.width).toBeLessThanOrEqual(cell!.x + cell!.width + 0.5)

    acceptConfirms(page)
    await row.getByTestId('delete-account').click()
    await expect(row).toHaveCount(0)
  })

  test('credit account with a negative opening balance displays its sign', async ({
    page,
  }) => {
    const name = uniqueName('Owed')
    await page.goto('/accounts')

    await page.getByTestId('account-name').fill(name)
    await page.getByTestId('account-kind').selectOption('credit')
    await page.getByTestId('create-account').click()

    const row = page.locator('.account-row', { hasText: name })
    const openingInput = row.getByTestId('opening-balance')
    await openingInput.fill('-2799.68')
    await openingInput.dispatchEvent('change')
    await expect(row.locator('.acct-balance')).toHaveText('-$2,799.68')

    acceptConfirms(page)
    await row.getByTestId('delete-account').click()
    await expect(row).toHaveCount(0)
  })

  test('a blank account name cannot be submitted', async ({ page }) => {
    await page.goto('/accounts')
    const countBefore = await page.locator('.account-row').count()

    // Leave the name empty and submit — native `required` validation must block it.
    await page.getByTestId('create-account').click()

    // No new row materializes for an empty name, and the input stays empty.
    await expect(page.locator('.account-row')).toHaveCount(countBefore)
    await expect(page.getByTestId('account-name')).toHaveValue('')
  })

  test('an account that owns ledger transactions can still be deleted', async ({
    page,
  }) => {
    const name = `Delete Data ${Date.now()}`
    await page.goto('/accounts')
    await page.getByTestId('account-name').fill(name)
    await page.getByTestId('account-kind').selectOption('checking')
    await page.getByTestId('create-account').click()

    // Give the account a transaction so deletion must cascade its data.
    await page
      .locator('.account-row', { hasText: name })
      .locator('.account-link')
      .first()
      .click()
    await page.getByTestId('field-payee').fill('Seed')
    await page.getByTestId('field-date').fill('2026-08-01')
    await page.getByTestId('field-amount').fill('5.00')
    await page.getByTestId('save').click()
    await expect(page.locator('.lv-row', { hasText: 'Seed' })).toHaveCount(1)

    // Deleting must succeed (regression: used to 500 on accounts with data).
    await page.goto('/accounts')
    acceptConfirms(page)
    const row = page.locator('.account-row', { hasText: name })
    await row.getByTestId('delete-account').click()
    await expect(row).toHaveCount(0)
    await expect(page.getByTestId('group-checking').getByText(name)).toHaveCount(0)
  })

  test('cancelling the delete confirmation keeps the account', async ({ page }) => {
    const name = uniqueName('Keep')
    await page.goto('/accounts')
    await page.getByTestId('account-name').fill(name)
    await page.getByTestId('account-kind').selectOption('checking')
    await page.getByTestId('create-account').click()

    const row = page.locator('.account-row', { hasText: name })
    await expect(row).toHaveCount(1)

    // Dismiss the native confirm — the account must be preserved.
    dismissConfirms(page)
    await row.getByTestId('delete-account').click()
    await expect(row).toHaveCount(1)

    // Clean up with an accepted confirm.
    acceptConfirms(page)
    await row.getByTestId('delete-account').click()
    await expect(row).toHaveCount(0)
  })

  test('dragging the sidebar divider resizes the sidebar width', async ({ page }) => {
    await page.goto('/accounts')
    const shell = page.locator('.app-sidebar')
    const before = (await shell.boundingBox())!.width
    expect(before).toBe(260)

    const divider = page.getByTestId('vertical-divider')
    const box = (await divider.boundingBox())!
    await page.mouse.move(box.x + box.width / 2, box.y + 50)
    await page.mouse.down()
    await page.mouse.move(box.x - 100, box.y + 50)
    await page.mouse.up()

    const after = (await shell.boundingBox())!.width
    expect(after).toBeLessThan(before)
  })
})
