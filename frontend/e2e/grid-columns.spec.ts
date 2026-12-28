import type { APIRequestContext, Locator, Page } from '@playwright/test'

import { expect, test } from './test'

/**
 * Grid column controls (#0435). Every grid derives its header, rows and track
 * list from one column model, and scrolls sideways inside its own frame when
 * its columns are wider than the frame (#0436).
 */

const API = process.env.MIDINERO_E2E_API_TARGET ?? 'http://127.0.0.1:8000'
const FIXTURE_DIR = '../backend/tests/fixtures'

async function createAccount(request: APIRequestContext, name: string) {
  const resp = await request.post(`${API}/api/accounts`, {
    data: { name, kind: 'checking' },
  })
  expect(resp.ok()).toBeTruthy()
  return (await resp.json()) as { id: number }
}

/** A hand-entered bill, then the statement that proposes a match to it. */
async function ledgerWithComparisonRow(page: Page, request: APIRequestContext) {
  const account = await createAccount(request, `Grid ${Date.now()}`)
  await page.goto(`/accounts/${account.id}`)
  await page.getByTestId('field-payee').fill('Recon Bill Row')
  await page.getByTestId('field-date').fill('2026-08-10')
  await page.getByTestId('field-amount').fill('45.50')
  await page.getByTestId('save').click()
  await expect(page.locator('.lv-row[data-status="manual"]')).toHaveCount(1)

  await page.goto('/import')
  await page.getByTestId('file-input').setInputFiles(`${FIXTURE_DIR}/recon_bank.qfx`)
  await page.getByTestId('parse-button').click()
  await page.getByTestId('target-account').selectOption(String(account.id))
  await page.getByTestId('commit-button').click()
  await expect(page).toHaveURL(new RegExp(`/accounts/${account.id}$`))
  await expect(page.locator('.lv-super')).toHaveCount(1)
  return account
}

async function box(locator: Locator) {
  const b = await locator.boundingBox()
  expect(b).not.toBeNull()
  return b!
}

/** The page itself never scrolls sideways; only a grid frame does. */
async function expectPageDoesNotScrollSideways(page: Page) {
  const overflow = await page.evaluate(() => {
    const main = document.querySelector('main')!
    const root = document.documentElement
    return Math.max(
      main.scrollWidth - main.clientWidth,
      root.scrollWidth - root.clientWidth,
    )
  })
  expect(overflow).toBeLessThanOrEqual(0)
}

test('the ledger scrolls sideways with its header and comparison rows aligned', async ({
  page,
  request,
}) => {
  await ledgerWithComparisonRow(page, request)
  await page.setViewportSize({ width: 760, height: 760 })

  const frame = page.getByTestId('lv-container')
  const scroll = await frame.evaluate((el) => ({
    scrollWidth: el.scrollWidth,
    clientWidth: el.clientWidth,
  }))
  expect(scroll.scrollWidth).toBeGreaterThan(scroll.clientWidth)
  await expectPageDoesNotScrollSideways(page)

  for (const left of [0, 150, 100000]) {
    await frame.evaluate((el, x) => (el.scrollLeft = x), left)
    const header = await box(page.getByTestId('lv-header'))
    const row = await box(page.locator('.lv-row').first())
    const comparison = await box(page.locator('.lv-super').first())
    // Header, base rows and the comparison row move together and share edges.
    expect(Math.abs(row.x - header.x)).toBeLessThan(1)
    expect(Math.abs(row.width - header.width)).toBeLessThan(1)
    expect(Math.abs(comparison.x - row.x)).toBeLessThan(1)
    expect(Math.abs(comparison.width - row.width)).toBeLessThan(1)

    // The last header cell's right edge is the last row cell's right edge.
    const headBalance = await box(
      page.locator('[data-test="lv-header"] [data-column="balance"]'),
    )
    const rowBalance = await box(page.locator('.lv-row').first().locator('> *').last())
    expect(
      Math.abs(headBalance.x + headBalance.width - (rowBalance.x + rowBalance.width)),
    ).toBeLessThan(1)

    // The checkbox sits in the same column on both kinds of row.
    const baseCheck = await box(page.locator('.lv-row input[type="checkbox"]').first())
    const superCheck = await box(
      page.locator('.lv-super input[type="checkbox"]').first(),
    )
    expect(Math.abs(baseCheck.x - superCheck.x)).toBeLessThan(1)
  }

  // Virtual scrolling still renders a window of rows, not every row.
  await expect(page.locator('.lv-row, .lv-super')).not.toHaveCount(0)
})

test("Bills' Actions column scrolls into view at a narrow width", async ({
  page,
  request,
}) => {
  const account = await createAccount(request, 'Grid bills checking')
  const payee = await (
    await request.post(`${API}/api/payees`, { data: { name: 'Grid Utility' } })
  ).json()
  const created = await request.post(`${API}/api/recurring`, {
    data: {
      kind: 'bill',
      budget_only: false,
      payee_id: payee.id,
      account_id: account.id,
      amount: '80.00',
      frequency: 'monthly',
      next_date: '2026-12-01',
    },
  })
  expect(created.ok()).toBeTruthy()

  await page.setViewportSize({ width: 760, height: 700 })
  await page.goto('/bills')
  const frame = page.getByTestId('bills-grid')
  const del = page.getByTestId('delete-row').first()
  await expect(del).toBeAttached()

  const frameBox = await box(frame)
  expect((await box(del)).x).toBeGreaterThan(frameBox.x + frameBox.width)
  await expectPageDoesNotScrollSideways(page)

  await frame.evaluate((el) => (el.scrollLeft = el.scrollWidth))
  const delBox = await box(del)
  expect(delBox.x + delBox.width).toBeLessThanOrEqual(frameBox.x + frameBox.width)
  await expect(del).toBeVisible()
  // The sticky header scrolled with the rows: Actions sits above the buttons.
  const actionsHead = await box(
    page.locator('[data-test="grid-head"] [data-column="actions"]'),
  )
  const actionsCell = await box(del.locator('xpath=..'))
  expect(Math.abs(actionsHead.x - actionsCell.x)).toBeLessThan(1)
})

test('a saved layout is applied on load and survives a reload (#0437)', async ({
  page,
  request,
}) => {
  await createAccount(request, 'Grid layout checking')
  const saved = await request.put(`${API}/api/settings/grid-layouts/accounts`, {
    data: {
      order: ['balance', 'name', 'kind', 'opening', 'gone'],
      hidden: ['kind'],
      widths: { name: 240 },
    },
  })
  expect(saved.ok()).toBeTruthy()

  const headers = page.locator('.aheader [data-column]')
  await page.goto('/accounts')
  // `gone` is dropped; `cycle`, which the layout omits, keeps its default place.
  await expect(headers).toHaveText([
    'Balance',
    'Name',
    'Opening balance',
    'Statement cycle',
    'Actions',
  ])
  await expect(page.locator('.aheader')).toHaveAttribute('style', /240px/)

  await page.reload()
  await expect(headers).toHaveText([
    'Balance',
    'Name',
    'Opening balance',
    'Statement cycle',
    'Actions',
  ])

  // Resetting returns the defaults.
  expect(
    (await request.delete(`${API}/api/settings/grid-layouts/accounts`)).status(),
  ).toBe(204)
  await page.reload()
  await expect(headers).toHaveText([
    'Name',
    'Type',
    'Balance',
    'Opening balance',
    'Statement cycle',
    'Actions',
  ])
})

/** Drag a header divider by `dx` pixels with a real mouse. */
async function dragDivider(page: Page, divider: Locator, dx: number) {
  // Let Playwright wait for the divider to settle and receive pointer events.
  await divider.hover()
  const b = await box(divider)
  const x = b.x + b.width / 2
  const y = b.y + b.height / 2
  const endX = Math.max(1, Math.min(x + dx, page.viewportSize()!.width - 1))
  await page.mouse.down()
  await page.mouse.move(endX, y, { steps: 5 })
  await page.mouse.up()
}

test('a ledger column resizes by dragging, by keyboard and back to default (#0438)', async ({
  page,
  request,
}) => {
  await ledgerWithComparisonRow(page, request)
  await page.setViewportSize({ width: 1280, height: 760 })
  const writes: string[] = []
  page.on('request', (r) => {
    if (r.method() === 'PUT' && r.url().includes('/api/settings/grid-layouts/')) {
      writes.push(r.url())
    }
  })

  const head = page.locator('[data-test="lv-header"] [data-column="payee"]')
  const cell = page.locator('.lv-row .payee').first()
  const divider = page.getByTestId('resize-payee')
  await expect(divider).toHaveCSS('cursor', 'col-resize')
  await expect(divider).toHaveAttribute('role', 'separator')
  const before = (await box(head)).width

  // Rows follow the drag, and one layout write lands on release.
  await dragDivider(page, divider, 150)
  await expect.poll(async () => (await box(head)).width).toBeCloseTo(before + 150, 0)
  expect(Math.abs((await box(cell)).width - (await box(head)).width)).toBeLessThan(1)
  await expect.poll(() => writes.length).toBe(1)
  // The comparison row still spans exactly the base rows' width.
  const row = await box(page.locator('.lv-row').first())
  const comparison = await box(page.locator('.lv-super').first())
  expect(Math.abs(comparison.width - row.width)).toBeLessThan(1)
  expect(Math.abs(comparison.x - row.x)).toBeLessThan(1)

  // The width survives a reload.
  const resized = (await box(head)).width
  await page.reload()
  await expect.poll(async () => (await box(head)).width).toBeCloseTo(resized, 0)

  // Never below the column's minimum (80px for Payee / Memo).
  await dragDivider(page, page.getByTestId('resize-payee'), -1000)
  await expect.poll(async () => (await box(head)).width).toBeCloseTo(80, 0)

  // Arrow keys step it by 16px.
  await page.getByTestId('resize-payee').focus()
  await page.keyboard.press('ArrowRight')
  await page.keyboard.press('ArrowRight')
  await expect.poll(async () => (await box(head)).width).toBeCloseTo(112, 0)

  // Double-click returns it to its default, flexible width.
  await page.getByTestId('resize-payee').dblclick()
  await expect.poll(async () => (await box(head)).width).toBeCloseTo(before, 0)
  await expect(page.getByTestId('lv-header')).toHaveAttribute(
    'style',
    /minmax\(160px, 1fr\)/,
  )
})

test('dragging a Bills header divider resizes without sorting (#0438)', async ({
  page,
  request,
}) => {
  const account = await createAccount(request, 'Resize bills checking')
  for (const [name, date] of [
    ['Zeta Water', '2026-12-01'],
    ['Alpha Power', '2026-12-20'],
  ]) {
    const payee = await (
      await request.post(`${API}/api/payees`, { data: { name } })
    ).json()
    const created = await request.post(`${API}/api/recurring`, {
      data: {
        kind: 'bill',
        budget_only: false,
        payee_id: payee.id,
        account_id: account.id,
        amount: '50.00',
        frequency: 'monthly',
        next_date: date,
      },
    })
    expect(created.ok()).toBeTruthy()
  }
  await page.goto('/bills')
  const names = page.getByTestId('payee-name')
  await expect(names).toHaveText(['Zeta Water', 'Alpha Power'])

  const head = page.locator('[data-test="grid-head"] [data-column="payee"]')
  const before = (await box(head)).width
  await dragDivider(page, page.getByTestId('resize-payee'), 120)
  await expect.poll(async () => (await box(head)).width).toBeCloseTo(before + 120, 0)
  // Still sorted by due date: the Payee header's click did not fire.
  await expect(names).toHaveText(['Zeta Water', 'Alpha Power'])
  // Clicking the header itself still sorts.
  await page.getByTestId('sort-payee').click()
  await expect(names).toHaveText(['Alpha Power', 'Zeta Water'])
})

const headerIds = (page: Page, header: string) =>
  page
    .locator(`${header} [data-column]`)
    .evaluateAll((cells) => cells.map((c) => c.getAttribute('data-column')))

test('the column chooser hides and moves ledger columns, changing only what is drawn (#0439)', async ({
  page,
  request,
}) => {
  await ledgerWithComparisonRow(page, request)
  const total = await page.getByTestId('lv-total').textContent()
  const button = page.getByTestId('choose-columns')
  await expect(button).toHaveAttribute('aria-label', 'Choose columns')

  await button.click()
  const dialog = page.getByTestId('column-chooser')
  await expect(dialog).toBeVisible()
  // Fixed columns are not offered.
  await expect(dialog.locator('[data-test^="chooser-row-"]')).toHaveCount(7)
  await expect(page.getByTestId('chooser-row-select')).toHaveCount(0)
  await page.getByTestId('chooser-show-balance').uncheck()
  await page.getByTestId('chooser-show-check').uncheck()
  for (let i = 0; i < 4; i++) await page.getByTestId('chooser-up-amount').click()
  await page.getByTestId('column-chooser-save').click()
  await expect(dialog).toBeHidden()

  expect(await headerIds(page, '[data-test="lv-header"]')).toEqual([
    'select',
    'amount',
    'date',
    'label',
    'payee',
    'source',
  ])
  // Totals, selection and masking are untouched.
  await expect(page.getByTestId('lv-total')).toHaveText(total ?? '')
  await page.locator('.lv-row input[type="checkbox"]').first().check()
  await expect(page.getByTestId('selected-count')).toHaveText(/1 selected/)
  const amountCell = page.locator('.lv-row').first().locator('.num').first()
  await expect(amountCell).toHaveText(/\$\d/)
  await page.getByTestId('mask-toggle').click()
  await expect(amountCell).toHaveText(/\$X/)
  await page.getByTestId('mask-toggle').click()

  // The arrangement survives a reload; Reset to default restores everything.
  await page.reload()
  await expect(
    page.locator('[data-test="lv-header"] [data-column]').nth(1),
  ).toHaveAttribute('data-column', 'amount')
  await page.getByTestId('choose-columns').click()
  await page.getByTestId('column-chooser-reset').click()
  await expect(page.getByTestId('column-chooser')).toBeHidden()
  expect(await headerIds(page, '[data-test="lv-header"]')).toEqual([
    'select',
    'date',
    'label',
    'payee',
    'check',
    'amount',
    'source',
    'balance',
  ])
  await expect(page.getByTestId('choose-columns')).toBeFocused()
})

test('the chooser reorders by drag, discards on Escape and keeps one column (#0439)', async ({
  page,
  request,
}) => {
  await createAccount(request, 'Chooser checking')
  await page.goto('/accounts')
  const defaults = ['name', 'kind', 'balance', 'opening', 'cycle', 'actions']
  await expect.poll(() => headerIds(page, '.aheader')).toEqual(defaults)

  const dragRow = async (from: string, below: string) => {
    const grip = await box(page.getByTestId(`chooser-grip-${from}`))
    const target = await box(page.getByTestId(`chooser-row-${below}`))
    await page.mouse.move(grip.x + grip.width / 2, grip.y + grip.height / 2)
    await page.mouse.down()
    await page.mouse.move(grip.x + grip.width / 2, target.y + target.height - 2, {
      steps: 8,
    })
    await page.mouse.up()
  }

  // Escape discards a drag and returns focus to the button.
  await page.getByTestId('choose-columns').click()
  await dragRow('name', 'balance')
  await expect(page.locator('[data-test^="chooser-row-"]').nth(2)).toHaveAttribute(
    'data-column',
    'name',
  )
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('column-chooser')).toBeHidden()
  await expect(page.getByTestId('choose-columns')).toBeFocused()
  expect(await headerIds(page, '.aheader')).toEqual(defaults)

  // The same drag, saved.
  await page.getByTestId('choose-columns').click()
  await dragRow('name', 'balance')
  await page.getByTestId('column-chooser-save').click()
  expect(await headerIds(page, '.aheader')).toEqual([
    'kind',
    'balance',
    'name',
    'opening',
    'cycle',
    'actions',
  ])

  // At least one column stays visible: Accounts' Actions is always shown, so
  // every other box can be unticked while its own stays locked on.
  await page.getByTestId('choose-columns').click()
  for (const id of ['kind', 'balance', 'name', 'opening', 'cycle']) {
    await page.getByTestId(`chooser-show-${id}`).uncheck()
  }
  await expect(page.getByTestId('chooser-show-actions')).toBeChecked()
  await expect(page.getByTestId('chooser-show-actions')).toBeDisabled()
  await page.getByTestId('column-chooser-cancel').click()
})

test('hiding a search column leaves the matches and the sum alone (#0439)', async ({
  page,
  request,
}) => {
  await ledgerWithComparisonRow(page, request)
  await page.goto('/ledger/search')
  await page.getByTestId('filter-date-range').selectOption('all_time')
  await page.getByTestId('search-submit').click()
  const rows = page.locator('[data-test^="search-row-"]')
  await expect(rows).not.toHaveCount(0)
  const count = await rows.count()
  const summary = await page.getByTestId('search-summary').textContent()

  await page.getByTestId('choose-columns').click()
  await page.getByTestId('chooser-show-amount').uncheck()
  await page.getByTestId('chooser-show-account').uncheck()
  await page.getByTestId('column-chooser-save').click()
  expect(await headerIds(page, '.results-header')).toEqual([
    'select',
    'date',
    'type',
    'payee',
    'label',
  ])
  await expect(rows).toHaveCount(count)
  await expect(page.getByTestId('search-summary')).toHaveText(summary ?? '')

  // The last ticked box cannot be unticked.
  await page.getByTestId('choose-columns').click()
  for (const id of ['date', 'type', 'payee']) {
    await page.getByTestId(`chooser-show-${id}`).uncheck()
  }
  await expect(page.getByTestId('chooser-show-label')).toBeChecked()
  await expect(page.getByTestId('chooser-show-label')).toBeDisabled()
  await page.getByTestId('column-chooser-cancel').click()
})

test('the chooser button stays put while the grid scrolls sideways (#0439)', async ({
  page,
  request,
}) => {
  const account = await createAccount(request, 'Chooser bills checking')
  const payee = await (
    await request.post(`${API}/api/payees`, { data: { name: 'Chooser Utility' } })
  ).json()
  await request.post(`${API}/api/recurring`, {
    data: {
      kind: 'bill',
      budget_only: false,
      payee_id: payee.id,
      account_id: account.id,
      amount: '80.00',
      frequency: 'monthly',
      next_date: '2026-12-01',
    },
  })
  await page.setViewportSize({ width: 760, height: 700 })
  await page.goto('/bills')
  const frame = page.getByTestId('bills-grid')
  const button = page.getByTestId('choose-columns')
  const at = async () => {
    const b = await box(button)
    const f = await box(frame)
    expect(b.x + b.width).toBeLessThanOrEqual(f.x + f.width)
    expect(b.y).toBeGreaterThanOrEqual(f.y)
    return b
  }
  const before = await at()
  await frame.evaluate((el) => (el.scrollLeft = el.scrollWidth))
  const after = await at()
  expect(after.x).toBe(before.x)
  await expect(button).toBeVisible()
  await button.click()
  await expect(page.getByTestId('column-chooser')).toBeVisible()
})

test('Bills columns can sit to the right of Actions, which never hides (#0439)', async ({
  page,
  request,
}) => {
  const account = await createAccount(request, 'Actions checking')
  const payee = await (
    await request.post(`${API}/api/payees`, { data: { name: 'Actions Utility' } })
  ).json()
  await request.post(`${API}/api/recurring`, {
    data: {
      kind: 'bill',
      budget_only: false,
      payee_id: payee.id,
      account_id: account.id,
      amount: '80.00',
      frequency: 'monthly',
      next_date: '2026-12-01',
    },
  })
  await page.goto('/bills')
  await page.getByTestId('choose-columns').click()
  await expect(page.getByTestId('chooser-show-actions')).toBeDisabled()
  await expect(page.getByTestId('chooser-show-actions')).toBeChecked()
  for (let i = 0; i < 2; i++) await page.getByTestId('chooser-up-actions').click()
  await page.getByTestId('column-chooser-save').click()
  const ids = await headerIds(page, '[data-test="grid-head"]')
  expect(ids.slice(-3)).toEqual(['actions', 'account', 'memo'])
  // The row's buttons moved with their header.
  const head = await box(
    page.locator('[data-test="grid-head"] [data-column="actions"]'),
  )
  const edit = await box(page.getByTestId('edit-row').first())
  expect(edit.x).toBeGreaterThanOrEqual(head.x)
  expect(edit.x).toBeLessThan(head.x + head.width)
})
