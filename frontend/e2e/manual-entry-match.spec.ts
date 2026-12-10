import { expect, test } from './test'

/**
 * Phase 6 / issue #0035: manual-entry ↔ import reconciliation, end to end.
 *
 * A manually-entered transaction (typed through the ledger editor) must be
 * reconciled to the bank deposit/withdrawal that comes back in when the
 * corresponding statement is imported into the SAME account. This is the
 * regression guard for the browser-visible flow:
 *
 *   * A confident manual-entry match compares the bank and manual entries in
 *     one row with Accept / Unmatch actions in LedgerVirtualScroll.vue.
 *   * Accept deletes the manual copy and marks the imported row matched —
 *     nothing double-counts.
 *   * Unmatch keeps BOTH rows so the user can (re)decide later.
 *
 * Data comes from `backend/tests/fixtures/recon_bank.qfx`: a CREDIT +300.00
 * "Recon Deposit Row" (DTPOSTED 2026-08-14) and a DEBIT -45.50 "Recon Bill
 * Row" (DTPOSTED 2026-08-10).
 *
 * The test hand-enters the bill row, imports the statement into the same
 * account, and checks the manual-match proposal.
 */

const FIXTURE_DIR = '../backend/tests/fixtures'

interface TestAccount {
  id: number
  name: string
}

/** Create a fresh checking account through the real API (via the Vite proxy). */
async function createAccount(
  request: import('@playwright/test').APIRequestContext,
  name: string,
): Promise<TestAccount> {
  const resp = await request.post('/api/accounts', {
    data: { name, kind: 'checking' },
  })
  expect(resp.ok()).toBeTruthy()
  return (await resp.json()) as TestAccount
}

/**
 * Enter a manual Withdrawal through the ledger editor: payee "Recon Bill Row",
 * unsigned amount 45.50, date 2026-08-10. The editor's default tab is
 * Withdrawal, and the editor amount is unsigned (the backend derives the sign).
 */
async function enterBillRowManual(
  page: import('@playwright/test').Page,
  accountId: number,
) {
  await page.goto(`/accounts/${accountId}`)
  await expect(page.getByTestId('ledger-view')).toBeVisible()

  // The editor is always visible in "new" mode (no separate New button); its
  // default tab is Withdrawal, matching the money-out entry we enter below.
  await expect(page.getByTestId('tab-withdrawal')).toHaveClass(/active/)
  await page.getByTestId('field-payee').fill('Recon Bill Row')
  await page.getByTestId('field-date').fill('2026-08-10')
  await page.getByTestId('field-amount').fill('45.50')
  await page.getByTestId('save').click()

  // The manual copy shows as a "Manual" row (data-status="manual").
  const manualRow = page.locator('.lv-row[data-status="manual"]', {
    hasText: 'Recon Bill Row',
  })
  await expect(manualRow).toHaveCount(1)
  await expect(manualRow).toHaveText(/45\.50/)
}

/**
 * Import recon_bank.qfx into an EXISTING (API-created, unbound) account —
 * create-new-toggle left unchecked and the account picked from the dropdown.
 * Lands back on the account's ledger.
 */
async function importIntoAccount(
  page: import('@playwright/test').Page,
  accountId: number,
) {
  await page.goto('/import')
  await page.getByTestId('file-input').setInputFiles(`${FIXTURE_DIR}/recon_bank.qfx`)
  await page.getByTestId('parse-button').click()
  await expect(page.getByTestId('preview')).toBeVisible()

  // create-new-toggle is unchecked by default; choose the existing account.
  await expect(page.getByTestId('create-new-toggle')).not.toBeChecked()
  await page.getByTestId('target-account').selectOption(String(accountId))
  await page.getByTestId('commit-button').click()

  await expect(page).toHaveURL(new RegExp(`/accounts/${accountId}$`))
  await expect(page.getByTestId('ledger-view')).toBeVisible()
}

test.describe('manual-entry ↔ import reconciliation', () => {
  test('Accept reconciles a hand-entered bill to its imported row — no double count', async ({
    page,
    request,
  }) => {
    const account = await createAccount(request, `Manual Accept ${Date.now()}`)

    // 1. Hand-enter the bill row, then import the statement into same account.
    await enterBillRowManual(page, account.id)
    await importIntoAccount(page, account.id)

    // The proposal compares the bank and manual copies in one row.
    const proposal = page.locator('.lv-super', { hasText: 'Recon Bill Row' })
    await expect(proposal).toHaveCount(1)
    await expect(proposal.getByTestId('manual-match-proposed')).toBeVisible()
    await expect(proposal.getByTestId('manual-accept')).toBeVisible()
    await expect(proposal.getByTestId('manual-unmatch')).toBeVisible()

    await proposal.getByTestId('manual-accept').click()
    const importedBill = page.locator('.lv-row[data-status="imported"]', {
      hasText: 'Recon Bill Row',
    })
    await expect(importedBill.getByTestId('matched-manual')).toBeVisible()
    await expect(page.getByTestId('manual-match-proposed')).toHaveCount(0)

    // Only the two imported rows remain (deposit + bill); no orphaned manual row.
    await expect(page.locator('.lv-row')).toHaveCount(2)
    await expect(page.locator('.lv-row[data-status="manual"]')).toHaveCount(0)

    // 300.00 - 45.50 = 254.50 → no double-counting of the matched outflow.
    await expect(page.getByTestId('lv-total')).toHaveText(/\$254\.50/)
  })

  test('Unmatch keeps BOTH the manual row and the imported row', async ({
    page,
    request,
  }) => {
    const account = await createAccount(request, `Manual Unmatch ${Date.now()}`)

    await enterBillRowManual(page, account.id)
    await importIntoAccount(page, account.id)

    const proposal = page.locator('.lv-super', { hasText: 'Recon Bill Row' })
    await expect(proposal.getByTestId('manual-match-proposed')).toBeVisible()

    await proposal.getByTestId('manual-unmatch').click()
    const importedBill = page.locator('.lv-row[data-status="imported"]', {
      hasText: 'Recon Bill Row',
    })
    await expect(page.getByTestId('manual-match-proposed')).toHaveCount(0)
    await expect(importedBill.getByTestId('matched-manual')).toHaveCount(0)

    // Both the manual row and the imported row survive.
    await expect(
      page.locator('.lv-row[data-status="manual"]', { hasText: 'Recon Bill Row' }),
    ).toHaveCount(1)
    await expect(importedBill).toHaveCount(1)

    // 300.00 - 45.50 (manual) - 45.50 (imported) = 209.00 → both counted.
    await expect(page.getByTestId('lv-total')).toHaveText(/\$209\.00/)
  })
})
