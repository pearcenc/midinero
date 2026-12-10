import { expect, test } from './test'

/**
 * E2E coverage for the Import page’s QFX section: parsing a statement into a preview,
 * creating a new account, import into an existing account, re-import dedup and
 * auto-routing to a bound account, and the routing guards (credit↔bank mismatch,
 * and refusing to merge a second source into an already-bound account).
 *
 * Data-backed accounts are left behind; reset the DB before a fresh run.
 */

const FIXTURE_DIR = '../backend/tests/fixtures'

const BANK_VERBOSE = `${FIXTURE_DIR}/bank_verbose.qfx` // source 253177117/9000000201, 2 txns
const CREDIT_SINGLE = `${FIXTURE_DIR}/credit_singleline.qfx` // source synthetic-card-001, 3 txns
const BANK_SAVINGS = `${FIXTURE_DIR}/bank_savings.qfx` // source 072000326/9000000401, 5 txns
const BANK_JAMMED = `${FIXTURE_DIR}/bank_jammed.qfx` // source 053000219/9000000101, 3 txns

async function parse(page: import('@playwright/test').Page, path: string) {
  await page.getByTestId('file-input').setInputFiles(path)
  await page.getByTestId('parse-button').click()
  await expect(page.getByTestId('preview')).toBeVisible()
}

async function createAccount(
  page: import('@playwright/test').Page,
  kind: string,
  name: string,
) {
  await page.goto('/accounts')
  await page.getByTestId('account-name').fill(name)
  await page.getByTestId('account-kind').selectOption(kind)
  await page.getByTestId('create-account').click()
  await expect(page.locator('.account-row', { hasText: name })).toHaveCount(1)
}

test.describe('import view', () => {
  test('parsing a bank statement shows the source and transaction preview', async ({
    page,
  }) => {
    await page.goto('/import')
    await parse(page, BANK_VERBOSE)

    await expect(page.locator('.preview')).toContainText('bank')
    await expect(page.locator('.preview')).toContainText('253177117') // routing
    await expect(page.locator('.preview')).toContainText('9000000201') // account
    await expect(page.locator('.preview')).toContainText('Transactions (2)')
    await expect(page.locator('.preview')).toContainText('Total $2,013.52')
  })

  test('parsing a credit-card statement is detected as credit', async ({ page }) => {
    await page.goto('/import')
    await parse(page, CREDIT_SINGLE)

    await expect(page.locator('.preview')).toContainText('credit')
    await expect(page.locator('.preview')).toContainText('synthetic-card-001')
    await expect(page.locator('.preview')).toContainText('Transactions (3)')
    await expect(page.locator('.preview')).toContainText('Total -$452.66')
  })

  test('importing into a newly-created account lands on its ledger', async ({
    page,
  }) => {
    const name = `Import New ${Date.now()}`
    await page.goto('/import')
    await parse(page, BANK_VERBOSE)

    await page.getByTestId('create-new-toggle').check()
    await page.getByTestId('new-account-name').fill(name)
    await page.getByTestId('commit-button').click()

    // Redirected to the new account's ledger, now showing imported rows.
    await expect(page).toHaveURL(/\/accounts\/\d+$/)
    await expect(page.locator('.ledger-view')).toHaveCount(1)
    await expect(
      page.locator('.ledger-view > .mn-title-bar > .mn-page-title'),
    ).toHaveText(name)
    await expect(page.locator('.lv-row', { hasText: 'First Guild' })).toHaveCount(1)
    await expect(page.locator('.lv-row', { hasText: 'VENMO' })).toHaveCount(1)

    // Ledger balance 8276.74 anchors the current balance after the 2 inserts.
    await expect(page.getByTestId('lv-total')).toHaveText('$8,276.74')
    await expect(page.locator('.lv-row', { hasText: 'First Guild' })).toHaveAttribute(
      'data-status',
      'imported',
    )
  })

  test('re-importing a bound statement auto-routes and skips existing rows', async ({
    page,
  }) => {
    const name = `Import Re ${Date.now()}`
    // First import binds the source to this account (bank_verbose has 2 txns).
    await page.goto('/import')
    await parse(page, BANK_VERBOSE)
    await page.getByTestId('create-new-toggle').check()
    await page.getByTestId('new-account-name').fill(name)
    await page.getByTestId('commit-button').click()
    await expect(page).toHaveURL(/\/accounts\/\d+$/)
    await expect(page.locator('.lv-row')).toHaveCount(2)

    // Second parse of the same file auto-routes to the already-bound account.
    await page.goto('/import')
    await parse(page, BANK_VERBOSE)
    await expect(page.getByTestId('bound')).toBeVisible()

    // Commit redirects to the ledger; the 2 existing rows are deduped (still
    // 2, not 4) — the re-import added nothing new.
    await page.getByTestId('commit-button').click()
    await expect(page).toHaveURL(/\/accounts\/\d+$/)
    await expect(page.locator('.lv-row')).toHaveCount(2)
  })

  test('a credit-card statement cannot be imported into a bank account', async ({
    page,
  }) => {
    const name = `Bad Target Bank ${Date.now()}`
    await createAccount(page, 'checking', name)

    await page.goto('/import')
    await parse(page, CREDIT_SINGLE)
    await page.getByTestId('target-account').selectOption({ label: name })
    await page.getByTestId('commit-button').click()

    await expect(page.getByTestId('import-error')).toContainText(
      'import it into a Credit card account',
    )
  })

  test('a bank statement cannot be imported into a credit account', async ({
    page,
  }) => {
    const name = `Bad Target Credit ${Date.now()}`
    await createAccount(page, 'credit', name)

    await page.goto('/import')
    await parse(page, BANK_VERBOSE)
    await page.getByTestId('target-account').selectOption({ label: name })
    await page.getByTestId('commit-button').click()

    await expect(page.getByTestId('import-error')).toContainText(
      'import it into a Checking or Savings account',
    )
  })

  test('a second, different source is refused by an already-bound account', async ({
    page,
  }) => {
    const boundName = `Bound Acct ${Date.now()}`

    // Bind boundName to bank_savings's source (072000326/9000000401).
    await page.goto('/import')
    await parse(page, BANK_SAVINGS)
    await page.getByTestId('create-new-toggle').check()
    await page.getByTestId('new-account-name').fill(boundName)
    await page.getByTestId('commit-button').click()
    await expect(page).toHaveURL(/\/accounts\/\d+$/)

    // Now try to import a different source (bank_verbose, 253177117/9000000201)
    // into that same account — it must be refused, not silently merged.
    await page.goto('/import')
    await parse(page, BANK_VERBOSE)
    await page.getByTestId('target-account').selectOption({ label: boundName })
    await page.getByTestId('commit-button').click()

    await expect(page.getByTestId('import-error')).toContainText(
      'already linked to a different card or bank',
    )
  })

  test('importing into an existing bank account binds it and dedupes on re-import', async ({
    page,
  }) => {
    const name = `Existing Bank ${Date.now()}`
    await createAccount(page, 'checking', name)

    await page.goto('/import')
    await page.getByTestId('file-input').setInputFiles(BANK_JAMMED)
    await page.getByTestId('parse-button').click()
    await expect(page.getByTestId('preview')).toBeVisible()
    await page.getByTestId('target-account').selectOption({ label: name })
    await page.getByTestId('commit-button').click()

    await expect(page).toHaveURL(/\/accounts\/\d+$/)
    await expect(page.locator('.lv-row', { hasText: 'SERVICE FEE' })).toHaveCount(1)

    // Re-import the same file — all 3 rows dedupe (still 3, not 6).
    await page.goto('/import')
    await page.getByTestId('file-input').setInputFiles(BANK_JAMMED)
    await page.getByTestId('parse-button').click()
    await expect(page.getByTestId('preview')).toBeVisible()
    await page.getByTestId('commit-button').click()
    await expect(page).toHaveURL(/\/accounts\/\d+$/)
    await expect(page.locator('.lv-row')).toHaveCount(3)
  })

  test('a truly-empty account seeds the opening balance from the statement', async ({
    page,
  }) => {
    const name = `Seed Bal ${Date.now()}`
    // credit_singleline ledger balance 1234.56, txn sum = -2.66 - 500 + 50 = -452.66
    await page.goto('/import')
    await parse(page, CREDIT_SINGLE)
    await page.getByTestId('create-new-toggle').check()
    await page.getByTestId('new-account-name').fill(name)
    await page.getByTestId('commit-button').click()

    await expect(page).toHaveURL(/\/accounts\/\d+$/)
    // current = opening (1234.56 - (-452.66) = 1687.22) + inserted sum (-452.66) = 1234.56
    await expect(page.getByTestId('lv-total')).toHaveText('$1,234.56')
  })
})
