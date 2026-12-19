import { expect, test } from './test'

import { acceptConfirms, dismissConfirms } from './helpers'

/**
 * E2E coverage for the Ledger view: creating/editing/deleting transactions,
 * running-balance math, the footer total, source badges, the resizable editor
 * pane, and reloading when switching accounts from the sidebar.
 *
 * Each test creates its own account through the UI. The data-backed account is
 * left behind (reset the DB before a fresh run); names are unique per run.
 */

const FIXTURE_DIR = '../backend/tests/fixtures'

async function createAccount(
  page: import('@playwright/test').Page,
  kind: string,
  name: string,
): Promise<void> {
  await page.goto('/accounts')
  await page.getByTestId('account-name').fill(name)
  await page.getByTestId('account-kind').selectOption(kind)
  await page.getByTestId('create-account').click()
  const row = page.locator('.account-row', { hasText: name })
  await expect(row).toHaveCount(1)
}

async function openLedger(page: import('@playwright/test').Page, name: string) {
  await page
    .locator('.account-row', { hasText: name })
    .locator('.account-link')
    .first()
    .click()
  await expect(page.locator('.ledger-view')).toHaveCount(1)
}

async function addTxn(
  page: import('@playwright/test').Page,
  payee: string,
  date: string,
  amount: string,
  memo = '',
) {
  // The kind-tab editor (issue #0037) derives an entry's sign from the tab it
  // is entered on: Deposit = money in (+), Withdrawal = money out (-). The
  // amount field is unsigned; pick the tab matching the sign of `amount`.
  const negative = amount.startsWith('-')
  const cleanAmount = negative ? amount.slice(1) : amount
  await page.getByTestId(negative ? 'tab-withdrawal' : 'tab-deposit').click()
  await page.getByTestId('field-payee').fill(payee)
  if (memo) await page.getByTestId('field-memo').fill(memo)
  await page.getByTestId('field-date').fill(date)
  await page.getByTestId('field-amount').fill(cleanAmount)
  await page.getByTestId('save').click()
}

test.describe('ledger view', () => {
  test('a fresh account shows its name and an empty ledger with a zero total', async ({
    page,
  }) => {
    const name = `Ledger Empty ${Date.now()}`
    await createAccount(page, 'checking', name)
    await openLedger(page, name)

    await expect(
      page.locator('.ledger-view > .mn-title-bar > .mn-page-title'),
    ).toHaveText(name)
    await expect(page.getByTestId('lv-total')).toHaveText('$0.00')
    await expect(page.locator('.lv-row')).toHaveCount(0)
  })

  test('adding a transaction updates the running balance and footer total', async ({
    page,
  }) => {
    const name = `Ledger Add ${Date.now()}`
    await createAccount(page, 'checking', name)
    await openLedger(page, name)

    await addTxn(page, 'Acme Coffee', '2026-08-15', '12.50')
    const row = page.locator('.lv-row', { hasText: 'Acme Coffee' })
    await expect(row).toHaveCount(1)
    // Amount, then running balance, in the two numeric cells.
    await expect(row.locator('.num').nth(0)).toHaveText('$12.50')
    await expect(row.locator('.num').nth(1)).toHaveText('$12.50')
    await expect(page.getByTestId('lv-total')).toHaveText('$12.50')
  })

  test('running balances accumulate across multiple transactions', async ({ page }) => {
    const name = `Ledger Multi ${Date.now()}`
    await createAccount(page, 'checking', name)
    await openLedger(page, name)

    await addTxn(page, 'Payroll A', '2026-08-01', '100.00')
    await addTxn(page, 'Bill B', '2026-08-02', '-40.00')

    await expect(page.getByTestId('lv-total')).toHaveText('$60.00')

    const billRow = page.locator('.lv-row', { hasText: 'Bill B' })
    await expect(billRow.locator('.num').nth(1)).toHaveText('$60.00')

    // Oldest entry (Payroll A) sits at the top; scroll up to check its running total.
    await page.getByTestId('lv-container').evaluate((el) => {
      el.scrollTop = 0
    })
    const payrollRow = page.locator('.lv-row', { hasText: 'Payroll A' })
    await expect(payrollRow.locator('.num').nth(1)).toHaveText('$100.00')
    await expect(payrollRow.locator('.num').nth(0)).toHaveText('$100.00')
  })

  test('a manually-entered transaction is badged as Manual', async ({ page }) => {
    const name = `Ledger Source ${Date.now()}`
    await createAccount(page, 'checking', name)
    await openLedger(page, name)

    await addTxn(page, 'Manual Payee', '2026-08-15', '5.00')
    const row = page.locator('.lv-row', { hasText: 'Manual Payee' })
    await expect(row).toHaveAttribute('data-status', 'manual')
    await expect(row.locator('.source')).toHaveAttribute('aria-label', 'Manual')
  })

  test('editing a transaction saves the change', async ({ page }) => {
    const name = `Ledger Edit ${Date.now()}`
    await createAccount(page, 'checking', name)
    await openLedger(page, name)

    await addTxn(page, 'Original Payee', '2026-08-15', '20.00')

    // Select the row to load it into the editor, then edit payee + amount.
    await page.locator('.lv-row', { hasText: 'Original Payee' }).click()
    await expect(page.getByTestId('field-payee')).toHaveValue('Original Payee')

    await page.getByTestId('field-payee').fill('Renamed Payee')
    await page.getByTestId('field-amount').fill('21.50')
    await page.getByTestId('save').click()

    await expect(page.locator('.lv-row', { hasText: 'Renamed Payee' })).toHaveCount(1)
    await expect(page.locator('.lv-row', { hasText: 'Original Payee' })).toHaveCount(0)
    await expect(page.getByTestId('lv-total')).toHaveText('$21.50')
  })

  test('deleting a transaction removes it and adjusts the total', async ({ page }) => {
    const name = `Ledger Delete ${Date.now()}`
    await createAccount(page, 'checking', name)
    await openLedger(page, name)

    await addTxn(page, 'Doomed Payee', '2026-08-15', '77.00')
    await expect(page.getByTestId('lv-total')).toHaveText('$77.00')

    await page.locator('.lv-row', { hasText: 'Doomed Payee' }).click()
    acceptConfirms(page)
    await page.getByTestId('delete').click()

    await expect(page.locator('.lv-row', { hasText: 'Doomed Payee' })).toHaveCount(0)
    await expect(page.getByTestId('lv-total')).toHaveText('$0.00')
  })

  test('cancelling the delete confirmation keeps the transaction', async ({ page }) => {
    const name = `Ledger Delete Cancel ${Date.now()}`
    await createAccount(page, 'checking', name)
    await openLedger(page, name)

    await addTxn(page, 'Kept Payee', '2026-08-15', '33.00')
    await page.locator('.lv-row', { hasText: 'Kept Payee' }).click()

    // Dismiss the native confirm — the transaction must be preserved.
    dismissConfirms(page)
    await page.getByTestId('delete').click()
    await expect(page.locator('.lv-row', { hasText: 'Kept Payee' })).toHaveCount(1)
    await expect(page.getByTestId('lv-total')).toHaveText('$33.00')
  })

  test('cancelling an edit restores the original field values', async ({ page }) => {
    const name = `Ledger Cancel ${Date.now()}`
    await createAccount(page, 'checking', name)
    await openLedger(page, name)

    await addTxn(page, 'Stable Payee', '2026-08-15', '9.00')
    await page.locator('.lv-row', { hasText: 'Stable Payee' }).click()

    await page.getByTestId('field-payee').fill('Should Not Persist')
    await page.getByTestId('cancel').click()

    // Cancel clears the editor back to the blank "new" form.
    await expect(page.getByTestId('field-payee')).toHaveValue('')
    await expect(page.locator('.lv-row', { hasText: 'Stable Payee' })).toHaveCount(1)
    await expect(
      page.locator('.lv-row', { hasText: 'Should Not Persist' }),
    ).toHaveCount(0)
  })

  test('the editor pane is a fixed-height band with a visible Save', async ({
    page,
  }) => {
    const name = `Ledger Pane ${Date.now()}`
    await createAccount(page, 'checking', name)
    await openLedger(page, name)

    // Issue #0038: the editor action row must stay visible/clickable. With the
    // drag divider removed (1e461f6) the editor pane is a fixed band, so the
    // Save button is always on screen without any resizing.
    const pane = page.locator('.editor-pane')
    await expect(pane).toBeVisible()
    const height = (await pane.boundingBox())!.height
    expect(height).toBeGreaterThan(0)

    // The densest field set (Transfer) still leaves the action row clickable.
    await page.getByTestId('tab-transfer').click()
    await expect(page.getByTestId('save')).toBeVisible()
    await expect(page.getByTestId('save')).toBeEnabled()
  })

  test('imported transaction can be edited and flagged as Edited since import', async ({
    page,
  }) => {
    const name = `Ledger Edited ${Date.now()}`

    // Import a small bank statement (bank_verbose.qfx has 2 transactions) so we
    // have imported rows with a stable, locatable payee.
    await page.goto('/import')
    await page
      .getByTestId('file-input')
      .setInputFiles(`${FIXTURE_DIR}/bank_verbose.qfx`)
    await page.getByTestId('parse-button').click()
    await page.getByTestId('create-new-toggle').check()
    await page.getByTestId('new-account-name').fill(name)
    await page.getByTestId('commit-button').click()

    // Lands on the account ledger. Rows default to the bottom (newest last).
    await expect(page.locator('.ledger-view')).toHaveCount(1)
    await expect(page.locator('.lv-row', { hasText: 'VENMO' })).toHaveCount(1)

    // All rows start as Imported.
    const venmoRow = page.locator('.lv-row', { hasText: 'VENMO' })
    await expect(venmoRow).toHaveAttribute('data-status', 'imported')
    await expect(venmoRow.locator('.source')).toHaveAttribute('aria-label', 'Imported')

    // Edit the VENMO row; it flips to imported_edited.
    await venmoRow.click()
    await page.getByTestId('field-payee').fill('VENMO EDITED')
    await page.getByTestId('save').click()

    const editedRow = page.locator('.lv-row', { hasText: 'VENMO EDITED' })
    await expect(editedRow).toHaveAttribute('data-status', 'imported_edited')
    await expect(editedRow.locator('.source')).toHaveAttribute(
      'aria-label',
      'Edited since import',
    )

    // The override warning appears once the edited row is selected in the editor.
    await editedRow.click()
    await expect(page.getByTestId('override-warning')).toBeVisible()
  })

  test('switching accounts from the sidebar reloads the ledger', async ({ page }) => {
    const nameA = `Switch A ${Date.now()}`
    const nameB = `Switch B ${Date.now()}`
    await createAccount(page, 'checking', nameA)
    await createAccount(page, 'checking', nameB)

    // Give each account one distinguishing transaction.
    await openLedger(page, nameA)
    await addTxn(page, 'Only In A', '2026-08-01', '1.00')

    await page.getByTestId('sidebar').locator('.account', { hasText: nameB }).click()
    await expect(
      page.locator('.ledger-view > .mn-title-bar > .mn-page-title'),
    ).toHaveText(nameB)
    await expect(page.locator('.lv-row', { hasText: 'Only In A' })).toHaveCount(0)

    await addTxn(page, 'Only In B', '2026-08-02', '2.00')
    await expect(page.locator('.lv-row', { hasText: 'Only In B' })).toHaveCount(1)

    // And back to A: its entry is present again.
    await page.getByTestId('sidebar').locator('.account', { hasText: nameA }).click()
    await expect(
      page.locator('.ledger-view > .mn-title-bar > .mn-page-title'),
    ).toHaveText(nameA)
    await expect(page.locator('.lv-row', { hasText: 'Only In A' })).toHaveCount(1)
  })
})

test('a memo draft preserves a label set by another client', async ({
  page,
  request,
}) => {
  const account = await request.post('/api/accounts', {
    data: { name: 'Concurrent checking', kind: 'checking' },
  })
  expect(account.ok()).toBe(true)
  const { id } = await account.json()
  const ledger = `/api/accounts/${id}/ledger`
  const created = await request.post(ledger, {
    data: {
      date: '2026-08-15',
      amount: '10.00',
      kind: 'withdrawal',
      payee: 'Concurrent payee',
    },
  })
  expect(created.ok()).toBe(true)
  const entry = await created.json()
  await page.goto(`/accounts/${id}`)
  const row = page.locator('.lv-row', { hasText: 'Concurrent payee' })
  await row.click()
  const memo = page.getByTestId('field-memo')
  await memo.fill('My memo draft')

  const label = await request.post('/api/labels', {
    data: { name: 'New shared label' },
  })
  expect(label.ok()).toBe(true)
  const createdLabel = await label.json()
  const labelled = await request.patch(`${ledger}/${entry.id}`, {
    data: { label_id: createdLabel.id },
  })
  expect(labelled.ok()).toBe(true)
  await expect(row).toContainText('New shared label')
  await expect(memo).toHaveValue('My memo draft')
  const save = page.waitForResponse(
    (response) =>
      response.request().method() === 'PATCH' &&
      new URL(response.url()).pathname === `${ledger}/${entry.id}`,
  )
  await page.getByTestId('save').click()
  const saved = await save
  expect(saved.ok()).toBe(true)
  expect(saved.request().postDataJSON()).toEqual({ memo: 'My memo draft' })
  expect(await saved.json()).toMatchObject({
    memo: 'My memo draft',
    label: { id: createdLabel.id },
  })
})

test('editing a legacy manual withdrawal preserves its negative amount and kind', async ({
  page,
  request,
}) => {
  const account = await request.post('/api/accounts', {
    data: { name: 'Legacy checking', kind: 'checking' },
  })
  expect(account.ok()).toBe(true)
  const { id } = await account.json()
  const ledger = `/api/accounts/${id}/ledger`
  const created = await request.post(ledger, {
    data: {
      date: '2026-08-15',
      amount: '-10.00',
      kind: 'manual',
      payee: 'Legacy withdrawal',
    },
  })
  expect(created.ok()).toBe(true)
  const entry = await created.json()
  await page.goto(`/accounts/${id}`)
  await page.locator('.lv-row', { hasText: 'Legacy withdrawal' }).click()
  await expect(page.getByTestId('field-amount')).toHaveValue('10')

  await page.getByTestId('field-amount').fill('15.25')
  const save = page.waitForResponse(
    (response) =>
      response.request().method() === 'PATCH' &&
      new URL(response.url()).pathname === `${ledger}/${entry.id}`,
  )
  await page.getByTestId('save').click()
  const saved = await save
  expect(saved.ok()).toBe(true)
  expect(saved.request().postDataJSON()).toEqual({ amount: '-15.25' })
  expect(await saved.json()).toMatchObject({ amount: '-15.25', kind: 'manual' })
  await expect(page.getByTestId('lv-total')).toHaveText('-$15.25')
})
