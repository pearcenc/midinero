import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import ImportMoneyView from '@/views/ImportMoneyView.vue'
import {
  commitMoneyImport,
  parseMoneyImport,
  getMoneyImportStatus,
} from '@/api/importMoney'

vi.mock('@/api/importMoney', () => ({
  parseMoneyImport: vi.fn(),
  commitMoneyImport: vi.fn(),
  getMoneyImportStatus: vi.fn(),
}))

vi.mock('@/stores/accounts', () => ({
  useAccountsStore: () => ({
    load: vi.fn().mockResolvedValue(undefined),
  }),
}))

const PREVIEW = {
  parse_id: 'abc123',
  label_sources: [],
  label_defaults: {},
  label_conflicts: [],
  bill_count: 1,
  deposit_count: 1,
  register_count: 1700,
  accounts: [
    {
      name: 'Checking',
      bill_count: 1,
      deposit_count: 1,
      posting_count: 500,
      reused_account_id: null,
    },
    {
      name: 'Savings',
      bill_count: 0,
      deposit_count: 1,
      posting_count: 1200,
      reused_account_id: 9,
    },
  ],
  series: [
    {
      kind: 'bill',
      payee: 'Acme Power',
      amount: '123.45',
      frequency: 'monthly',
      frequency_label: 'Monthly',
      next_due: '2026-09-01',
      last_posted: '2026-08-01',
      long_unpaid: false,
      money_account: 'Checking',
    },
    {
      kind: 'deposit',
      payee: 'Payroll',
      amount: '2500.00',
      frequency: 'biweekly',
      frequency_label: 'Every other week',
      next_due: '2026-09-04',
      last_posted: null,
      long_unpaid: true,
      money_account: 'Savings',
    },
  ],
}

function mountView() {
  return mount(ImportMoneyView, {
    global: { plugins: [createPinia()], stubs: { RouterLink: true } },
  })
}

/** Point the file input at a fake .mny, set the password, and parse. */
async function selectFileAndParse(
  wrapper: ReturnType<typeof mountView>,
  password = 'sekret',
) {
  await flushPromises()
  const input = wrapper.find('[data-test="money-file-input"]')
  const fakeFile = new File(['x'], 'synthetic.mny', {
    type: 'application/octet-stream',
  })
  Object.defineProperty(input.element, 'files', { value: [fakeFile] })
  await input.trigger('change')
  await wrapper.find('[data-test="money-password-input"]').setValue(password)
  await wrapper.find('[data-test="money-parse-button"]').trigger('click')
  await flushPromises()
}

describe('ImportMoneyView', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(getMoneyImportStatus).mockResolvedValue({
      imported: false,
      filename: null,
      imported_at: null,
      summary: null,
    })
    vi.mocked(parseMoneyImport).mockResolvedValue(PREVIEW as never)
  })

  it('shows create-vs-reuse accounts and the schedule preview', async () => {
    const wrapper = mountView()
    await selectFileAndParse(wrapper)

    expect(parseMoneyImport).toHaveBeenCalledWith(expect.any(File), 'sekret')
    const preview = wrapper.find('[data-test="money-preview"]')
    expect(preview.exists()).toBe(true)
    // Create badge for a Money account with no same-named app account.
    expect(wrapper.find('[data-test="money-account-Checking"]').text()).toContain(
      'Create new',
    )
    // Reuse badge for a Money account matching an existing app account.
    expect(wrapper.find('[data-test="money-account-Savings"]').text()).toContain(
      'Reuse existing',
    )
    const series = wrapper.find('[data-test="money-series-list"]')
    expect(series.text()).toContain('Acme Power')
    expect(series.text()).toContain('Payroll')
    expect(series.text()).toContain('long unpaid')
    // Per-account counts surface the recurring schedule AND the ledger history.
    expect(wrapper.find('[data-test="money-account-Checking"]').text()).toContain(
      '1 bill',
    )
    expect(wrapper.find('[data-test="money-account-Checking"]').text()).toContain(
      '1 deposit',
    )
    expect(wrapper.find('[data-test="money-account-Checking"]').text()).toContain(
      '500 ledger entries',
    )
    expect(wrapper.find('[data-test="money-account-Savings"]').text()).toContain(
      '1200 ledger entries',
    )
    // Schedule section surfaces the total register history a commit will import.
    expect(preview.text()).toContain('1700 ledger entries to import')
    expect(preview.text()).toContain('1 bill')
    expect(preview.text()).toContain('1 deposit')
  })

  it('commits with only the parse id and shows the summary', async () => {
    vi.mocked(commitMoneyImport).mockResolvedValue({
      created_count: 2,
      ledger_entries_inserted: 3400,
      accounts: [
        {
          money_account: 'Checking',
          account_id: 1,
          created: true,
          created_count: 2,
          ledger_inserted_count: 3400,
        },
      ],
    } as never)

    const wrapper = mountView()
    await selectFileAndParse(wrapper)
    await wrapper.find('[data-test="money-import-button"]').trigger('click')
    await flushPromises()

    expect(commitMoneyImport).toHaveBeenCalledWith('abc123')
    const summary = wrapper.find('[data-test="money-summary"]')
    expect(summary.exists()).toBe(true)
    // Series count reads as recurring schedules, not bare "series".
    expect(summary.text()).toContain('2 recurring schedules imported')
    // Total ledger rows written by the commit.
    expect(summary.text()).toContain('3400 ledger entries written')
    expect(summary.text()).toContain('Created')
    // Per-account series + per-account ledger rows written.
    expect(summary.text()).toContain('2 recurring schedules')
    expect(summary.text()).toContain('3400 ledger entries')
  })

  it('shows the completed import instead of another upload on a later visit', async () => {
    vi.mocked(getMoneyImportStatus).mockResolvedValue({
      imported: true,
      filename: 'books.mny',
      imported_at: '2026-11-24T12:00:00Z',
      summary: { created_count: 2, ledger_entries_inserted: 17, accounts: [] },
    })
    const wrapper = mountView()
    await flushPromises()
    expect(wrapper.find('[data-test="money-file-input"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="money-import-done"]').text()).toContain(
      'books.mny',
    )
    expect(wrapper.text()).toContain('To import again, start a new database.')
    expect(wrapper.find('[data-test="money-stored-summary"]').text()).toContain(
      '17 ledger entries',
    )
    expect(parseMoneyImport).not.toHaveBeenCalled()
  })

  it('keeps uploads unavailable if the status request fails', async () => {
    vi.mocked(getMoneyImportStatus).mockRejectedValue(new Error('Status unavailable'))
    const wrapper = mountView()
    await flushPromises()
    expect(wrapper.find('[data-test="money-file-input"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="money-import-error"]').text()).toContain(
      'Status unavailable',
    )
  })

  it('shows no override section when nothing conflicted', async () => {
    vi.mocked(commitMoneyImport).mockResolvedValue({
      created_count: 1,
      ledger_entries_inserted: 0,
      accounts: [],
    })
    const wrapper = mountView()
    await selectFileAndParse(wrapper)
    await wrapper.find('[data-test="money-import-button"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="money-summary"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="money-override-conflicts"]').exists()).toBe(false)
  })

  it('disables parsing until a file and password are chosen', async () => {
    const wrapper = mountView()
    await flushPromises()
    // Nothing selected yet — the Analyse button is disabled.
    const button = () => wrapper.find('[data-test="money-parse-button"]')
    expect(button().attributes('disabled')).toBeDefined()
    await button().trigger('click')
    await flushPromises()
    expect(parseMoneyImport).not.toHaveBeenCalled()
  })

  it('marks the .mny password input autocomplete="off"', async () => {
    // This is a one-off file password, not a site credential — password managers
    // must not offer to save/autofill it (see #0040).
    const wrapper = mountView()
    await flushPromises()
    const input = wrapper.find('[data-test="money-password-input"]')
    expect(input.attributes('autocomplete')).toBe('off')
    expect(input.attributes('type')).toBe('password')
  })
})

describe('native category labels', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(getMoneyImportStatus).mockResolvedValue({
      imported: false,
      filename: null,
      imported_at: null,
      summary: null,
    })
  })

  it('previews native names and imports without a hand-authored mapping', async () => {
    vi.mocked(parseMoneyImport).mockResolvedValue({
      ...PREVIEW,
      label_sources: ['category:EXPENSE:Food:Groceries'],
      label_defaults: { 'category:EXPENSE:Food:Groceries': 'Food-Groceries' },
      label_conflicts: [],
    } as never)
    vi.mocked(commitMoneyImport).mockResolvedValue({
      created_count: 0,
      ledger_entries_inserted: 1,
      accounts: [],
    })
    const wrapper = mountView()
    await selectFileAndParse(wrapper)
    expect(wrapper.find('[data-test="money-label-list"] input').element).toHaveProperty(
      'value',
      'Food-Groceries',
    )
    await wrapper.find('[data-test="money-import-button"]').trigger('click')
    await flushPromises()
    expect(commitMoneyImport).toHaveBeenCalledWith('abc123')
    expect(wrapper.find('[data-test="money-summary"]').exists()).toBe(true)
  })

  it('requires confirmation of ambiguous paths and submits explicit edits and skips', async () => {
    vi.mocked(parseMoneyImport).mockResolvedValue({
      ...PREVIEW,
      label_sources: ['category:A:B-C', 'category:A-B:C'],
      label_defaults: { 'category:A:B-C': 'A-B-C', 'category:A-B:C': 'A-B-C' },
      label_conflicts: ['category:A:B-C', 'category:A-B:C'],
    } as never)
    const wrapper = mountView()
    await selectFileAndParse(wrapper)
    const button = wrapper.find('[data-test="money-import-button"]')
    expect(button.attributes('disabled')).toBeDefined()
    const names = wrapper.findAll('.label-list input:not([type="checkbox"])')
    await names[0]!.setValue('Chosen category')
    await names[1]!.setValue('')
    for (const checkbox of wrapper.findAll('.label-list input[type="checkbox"]')) {
      await checkbox.setValue(true)
    }
    expect(button.attributes('disabled')).toBeUndefined()
    await button.trigger('click')
    await flushPromises()
    expect(commitMoneyImport).toHaveBeenCalledWith('abc123', {
      'category:A:B-C': 'Chosen category',
      'category:A-B:C': null,
    })
  })
})
