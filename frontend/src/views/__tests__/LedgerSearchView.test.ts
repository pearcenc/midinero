import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import {
  bulkSetSearchLabel,
  getSearchLabelSelection,
  searchLedger,
} from '@/api/ledgerSearch'
import type { Account, LedgerSearchPage } from '@/api/types'
import { useDataSyncStore } from '@/stores/dataSync'
import { useLedgerSearchStore } from '@/stores/ledgerSearch'
import { resolveLedgerSearchDateRange } from '@/utils/ledgerSearchDateRange'
import LedgerSearchView from '@/views/LedgerSearchView.vue'

vi.mock('@/api/ledgerSearch', () => ({
  searchLedger: vi.fn(),
  bulkSetSearchLabel: vi.fn(),
  getSearchLabelSelection: vi.fn(),
}))
vi.mock('@/api/accounts', () => ({
  listAccounts: vi.fn(),
  createAccount: vi.fn(),
  updateAccount: vi.fn(),
  deleteAccount: vi.fn(),
}))
vi.mock('@/api/recurring', () => ({
  listLabels: vi.fn(),
  createLabel: vi.fn(),
  updateLabelColor: vi.fn(),
  deleteLabel: vi.fn(),
}))

import { listAccounts } from '@/api/accounts'
import { listLabels } from '@/api/recurring'

const mockedSearch = vi.mocked(searchLedger)
const mockedBulkLabel = vi.mocked(bulkSetSearchLabel)
const mockedLabelSelection = vi.mocked(getSearchLabelSelection)
const mockedAccounts = vi.mocked(listAccounts)
const mockedLabels = vi.mocked(listLabels)

const account: Account = {
  id: 1,
  name: 'Checking',
  kind: 'checking',
  institution_name: null,
  opening_balance: '0',
  current_balance: '10.00',
  statement_close_day: null,
  payment_due_day: null,
  statement_balance: null,
  statement_balance_asof: null,
  credit_limit: null,
  interest_rate: null,
}

const page = (overrides: Partial<LedgerSearchPage> = {}): LedgerSearchPage => ({
  entries: [
    {
      id: 1,
      account_id: 1,
      account_name: 'Checking',
      date: '2026-08-01',
      amount: '-5.00',
      payee: 'Starbucks Coffee',
      memo: null,
      check_num: null,
      source: 'manual',
      status: 'manual',
      match_state: 'no_match',
      kind: 'withdrawal',
      label: { id: 9, name: 'dining', color: '#2563eb', spending_visible: true },
    },
  ],
  total_matches: 1,
  total_sum: '-5.00',
  prev_cursor: null,
  next_cursor: null,
  ...overrides,
})

describe('LedgerSearchView', () => {
  beforeEach(() => {
    localStorage.clear()
    mockedSearch.mockReset()
    mockedAccounts.mockReset()
    mockedLabels.mockReset()
    mockedBulkLabel.mockReset()
    mockedLabelSelection.mockReset()
    mockedAccounts.mockResolvedValue([account])
    mockedLabels.mockResolvedValue([
      { id: 9, name: 'dining', color: '#2563eb', spending_visible: true, usage: 0 },
    ])
    mockedSearch.mockResolvedValue(page())
    mockedBulkLabel.mockResolvedValue({ updated_count: 1 })
    mockedLabelSelection.mockResolvedValue({ uniform: true, label_id: 9 })
  })

  async function mountView() {
    const wrapper = mount(LedgerSearchView, {
      global: { plugins: [createPinia()] },
    })
    await flushPromises()
    return wrapper
  }

  it('loads accounts and labels on mount', async () => {
    await mountView()
    expect(mockedAccounts).toHaveBeenCalled()
    expect(mockedLabels).toHaveBeenCalled()
  })

  it('runs a search on submit and renders results + summary', async () => {
    const wrapper = await mountView()
    await wrapper.get('[data-test="search-q"]').setValue('coffee')
    await wrapper.get('[data-test="search-bar"]').trigger('submit')
    await flushPromises()

    const defaultDates = resolveLedgerSearchDateRange('year_to_date')
    expect(mockedSearch).toHaveBeenCalledWith({
      q: 'coffee',
      account_id: undefined,
      date_from: defaultDates.dateFrom,
      date_to: defaultDates.dateTo,
      amount_min: undefined,
      amount_max: undefined,
      kind: undefined,
      label: undefined,
      limit: 100,
    })

    const row = wrapper.get('[data-test="search-row-1"]')
    expect(row.text()).toContain('Starbucks Coffee')
    // New columns: type and label render for the match.
    expect(row.text()).toContain('Withdrawal')
    expect(wrapper.get('[data-test="search-entry-label"]').text()).toContain('dining')
    expect(wrapper.get('[data-test="search-summary"]').text()).toContain('1 match')
    expect(wrapper.get('[data-test="search-summary"]').text()).toContain('-$5.00')
  })

  it('keeps a live refresh and a scroll-driven search page in order', async () => {
    const starting = page({ prev_cursor: 'old' })
    const oldRow = { ...starting.entries[0], id: 2 }
    let finish!: (value: LedgerSearchPage) => void
    mockedSearch
      .mockResolvedValueOnce(starting)
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finish = resolve
          }),
      )
      .mockResolvedValueOnce(page({ entries: [oldRow] }))
    const wrapper = await mountView()
    await wrapper.get('[data-test="search-bar"]').trigger('submit')
    await flushPromises()
    useDataSyncStore().database++
    await flushPromises()
    await wrapper.get('.results-list').trigger('scroll')
    expect(mockedSearch).toHaveBeenCalledTimes(2)

    finish(page({ prev_cursor: 'fresh', entries: [{ ...starting.entries[0], id: 3 }] }))
    await flushPromises()
    expect(mockedSearch).toHaveBeenLastCalledWith(
      expect.objectContaining({ before: 'fresh' }),
    )
    expect(useLedgerSearchStore().entries.map(({ id }) => id)).toEqual([2, 3])
  })

  it('opens a newly returned result set at the newest bottom row', async () => {
    const wrapper = await mountView()
    const original = Object.getOwnPropertyDescriptor(
      HTMLElement.prototype,
      'scrollHeight',
    )
    Object.defineProperty(HTMLElement.prototype, 'scrollHeight', {
      configurable: true,
      get: () => 640,
    })
    await wrapper.get('[data-test="search-bar"]').trigger('submit')
    await flushPromises()
    expect((wrapper.get('.results-list').element as HTMLElement).scrollTop).toBe(640)
    if (original) Object.defineProperty(HTMLElement.prototype, 'scrollHeight', original)
    else
      delete (HTMLElement.prototype as unknown as Record<string, unknown>).scrollHeight
  })

  it('supports preset and custom date ranges', async () => {
    const wrapper = await mountView()
    expect(wrapper.get('[data-test="filter-date-range"]').element).toHaveProperty(
      'value',
      'year_to_date',
    )
    expect(wrapper.find('[data-test="filter-from"]').exists()).toBe(false)

    await wrapper.get('[data-test="filter-date-range"]').setValue('30_days')
    await wrapper.get('[data-test="search-bar"]').trigger('submit')
    await flushPromises()
    const presetDates = resolveLedgerSearchDateRange('30_days')
    expect(mockedSearch).toHaveBeenLastCalledWith(
      expect.objectContaining({
        date_from: presetDates.dateFrom,
        date_to: presetDates.dateTo,
      }),
    )

    await wrapper.get('[data-test="filter-date-range"]').setValue('custom')
    expect(wrapper.find('[data-test="filter-from"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="filter-to"]').exists()).toBe(true)
    await wrapper.get('[data-test="filter-from"]').setValue('2024-01-15')
    await wrapper.get('[data-test="filter-to"]').setValue('2024-02-20')
    await wrapper.get('[data-test="search-bar"]').trigger('submit')
    await flushPromises()
    expect(mockedSearch).toHaveBeenLastCalledWith(
      expect.objectContaining({
        date_from: '2024-01-15',
        date_to: '2024-02-20',
      }),
    )
  })

  it('restores every search filter after a fresh store is created', async () => {
    const first = await mountView()
    await first.get('[data-test="search-q"]').setValue('coffee')
    await first.get('[data-test="filter-account"]').setValue('1')
    await first.get('[data-test="filter-date-range"]').setValue('custom')
    await first.get('[data-test="filter-from"]').setValue('2024-03-01')
    await first.get('[data-test="filter-to"]').setValue('2024-03-31')
    await first.get('[data-test="filter-amount-min"]').setValue('-20')
    await first.get('[data-test="filter-amount-max"]').setValue('40')
    await first.get('[data-test="filter-kind"]').setValue('deposit')
    await first.get('[data-test="filter-label"]').setValue('dining')
    await flushPromises()
    first.unmount()

    const second = await mountView()
    expect(second.get('[data-test="search-q"]').element).toHaveProperty(
      'value',
      'coffee',
    )
    expect(second.get('[data-test="filter-account"]').element).toHaveProperty(
      'value',
      '1',
    )
    expect(second.get('[data-test="filter-date-range"]').element).toHaveProperty(
      'value',
      'custom',
    )
    expect(second.get('[data-test="filter-from"]').element).toHaveProperty(
      'value',
      '2024-03-01',
    )
    expect(second.get('[data-test="filter-to"]').element).toHaveProperty(
      'value',
      '2024-03-31',
    )
    expect(second.get('[data-test="filter-amount-min"]').element).toHaveProperty(
      'value',
      '-20',
    )
    expect(second.get('[data-test="filter-amount-max"]').element).toHaveProperty(
      'value',
      '40',
    )
    expect(second.get('[data-test="filter-kind"]').element).toHaveProperty(
      'value',
      'deposit',
    )
    expect(second.get('[data-test="filter-label"]').element).toHaveProperty(
      'value',
      'dining',
    )
  })

  it('sends the account filter and label filter when set', async () => {
    const wrapper = await mountView()
    await wrapper.get('[data-test="filter-account"]').setValue('1')
    await wrapper.get('[data-test="filter-label"]').setValue('dining')
    await wrapper.get('[data-test="search-bar"]').trigger('submit')
    await flushPromises()

    expect(mockedSearch).toHaveBeenCalledWith(
      expect.objectContaining({ account_id: 1, label: 'dining' }),
    )
  })

  it('supports filtering for entries with no label', async () => {
    const wrapper = await mountView()
    await wrapper.get('[data-test="filter-label"]').setValue('__no_label__')
    await wrapper.get('[data-test="search-bar"]').trigger('submit')
    await flushPromises()

    expect(mockedSearch).toHaveBeenCalledWith(
      expect.objectContaining({ label: '__no_label__' }),
    )
  })

  it('clear deliberately resets filters and preserved results', async () => {
    const wrapper = await mountView()
    await wrapper.get('[data-test="search-q"]').setValue('coffee')
    await wrapper.get('[data-test="search-bar"]').trigger('submit')
    await flushPromises()

    await wrapper.get('[data-test="search-clear"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-test="search-q"]').element).toHaveProperty('value', '')
    expect(wrapper.find('[data-test="search-row-1"]').exists()).toBe(false)
    expect(mockedSearch).toHaveBeenCalledTimes(1)
  })

  it('automatically pages older matches when scrolled near the top', async () => {
    mockedSearch.mockResolvedValueOnce(page({ prev_cursor: '2026-08-01:1' }))
    mockedSearch.mockResolvedValueOnce(
      page({
        entries: [{ ...page().entries[0], id: 2, payee: 'Older coffee' }],
        total_matches: 2,
        total_sum: '-9.00',
      }),
    )
    const wrapper = await mountView()
    await wrapper.get('[data-test="search-bar"]').trigger('submit')
    await flushPromises()

    const list = wrapper.get('.results-list')
    Object.defineProperty(list.element, 'scrollHeight', {
      configurable: true,
      value: 360,
    })
    list.element.scrollTop = 10
    await list.trigger('scroll')
    await flushPromises()

    expect(wrapper.find('[data-test="search-row-2"]').exists()).toBe(true)
    expect(
      wrapper.findAll('.result-row').map((row) => row.attributes('data-test')),
    ).toEqual(['search-row-2', 'search-row-1'])
    expect(wrapper.find('[data-test="load-more"]').exists()).toBe(false)
    expect(mockedSearch).toHaveBeenLastCalledWith(
      expect.objectContaining({ before: '2026-08-01:1' }),
    )
  })

  it('reports an error message on failure', async () => {
    mockedSearch.mockRejectedValueOnce(new Error('boom'))
    const wrapper = await mountView()
    await wrapper.get('[data-test="search-bar"]').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[data-test="search-error"]').text()).toContain('boom')
  })

  it('preserves results, pagination, and unsubmitted draft filters across remount', async () => {
    mockedSearch.mockResolvedValueOnce(page({ prev_cursor: '2026-08-01:1' }))
    mockedSearch.mockResolvedValueOnce(
      page({
        entries: [{ ...page().entries[0], id: 2, payee: 'Older coffee' }],
        total_matches: 2,
      }),
    )
    const pinia = createPinia()
    const first = mount(LedgerSearchView, { global: { plugins: [pinia] } })
    await flushPromises()
    await first.get('[data-test="search-q"]').setValue('submitted')
    await first.get('[data-test="search-bar"]').trigger('submit')
    await flushPromises()
    const list = first.get('.results-list')
    list.element.scrollTop = 10
    await list.trigger('scroll')
    await flushPromises()
    await first.get('[data-test="search-q"]').setValue('draft')
    const resultsElement = first.get('.results-list').element as HTMLElement
    resultsElement.scrollTop = 83
    first.unmount()

    const second = mount(LedgerSearchView, { global: { plugins: [pinia] } })
    await flushPromises()
    expect(second.get('[data-test="search-q"]').element).toHaveProperty(
      'value',
      'draft',
    )
    expect(second.get('[data-test="search-row-1"]').text()).toContain('Starbucks')
    expect(second.get('[data-test="search-row-2"]').text()).toContain('Older coffee')
    expect((second.get('.results-list').element as HTMLElement).scrollTop).toBe(83)
    expect(mockedSearch).toHaveBeenCalledTimes(2)
  })

  it('supports individual selection, select all, and bulk Set label', async () => {
    mockedSearch.mockResolvedValue(page({ total_matches: 3 }))
    mockedLabelSelection.mockResolvedValue({ uniform: false, label_id: null })
    const wrapper = await mountView()
    await wrapper.get('[data-test="search-bar"]').trigger('submit')
    await flushPromises()

    await wrapper.get('[aria-label="Select Starbucks Coffee"]').setValue(true)
    expect(wrapper.get('[data-test="selected-count"]').text()).toContain('1 selected')
    expect(wrapper.get('[data-test="select-all"]').element).toHaveProperty(
      'indeterminate',
      true,
    )
    await wrapper.get('[data-test="select-all"]').setValue(true)
    expect(wrapper.get('[data-test="selected-count"]').text()).toContain('3 selected')
    await wrapper.get('[data-test="set-label"]').trigger('click')
    await flushPromises()
    expect(mockedLabelSelection).toHaveBeenCalledWith(
      expect.objectContaining({ select_all: true, excluded_entry_ids: [] }),
    )
    // A mixed selection pre-selects nothing, so Confirm waits for a choice.
    expect(wrapper.find('[data-test="label-modal-mixed"]').exists()).toBe(true)
    expect(
      wrapper.get('[data-test="confirm-label"]').attributes('disabled'),
    ).toBeDefined()
    await wrapper.get('[data-test="label-choice-9"] input').setValue(true)
    await wrapper.get('[data-test="confirm-label"]').trigger('click')
    await flushPromises()

    expect(mockedBulkLabel).toHaveBeenCalledWith(
      expect.objectContaining({ select_all: true, label_id: 9 }),
    )
    expect(wrapper.find('[data-test="label-modal"]').exists()).toBe(false)
  })

  it('clears the label on every selected entry with [No Label]', async () => {
    const wrapper = await mountView()
    await wrapper.get('[data-test="search-bar"]').trigger('submit')
    await flushPromises()
    await wrapper.get('[aria-label="Select Starbucks Coffee"]').setValue(true)
    await wrapper.get('[data-test="set-label"]').trigger('click')
    await wrapper.get('[data-test="label-choice-none"] input').setValue(true)
    await wrapper.get('[data-test="confirm-label"]').trigger('click')
    await flushPromises()

    expect(mockedBulkLabel).toHaveBeenCalledWith({ entry_ids: [1], label_id: null })
  })

  it('orders Set label choices by usage, then name, after [No Label]', async () => {
    mockedLabels.mockResolvedValue([
      { id: 1, name: 'Zulu', color: '#2563eb', spending_visible: true, usage: 2 },
      { id: 2, name: 'Beta', color: '#7c3aed', spending_visible: true, usage: 8 },
      { id: 3, name: 'Alpha', color: '#059669', spending_visible: true, usage: 8 },
    ])
    const wrapper = await mountView()
    await wrapper.get('[data-test="search-bar"]').trigger('submit')
    await flushPromises()
    await wrapper.get('[aria-label="Select Starbucks Coffee"]').setValue(true)
    await wrapper.get('[data-test="set-label"]').trigger('click')

    expect(wrapper.findAll('.label-choice').map((choice) => choice.text())).toEqual([
      '[No Label]',
      'Alpha',
      'Beta',
      'Zulu',
    ])
  })

  it('reports a bulk mutation error without claiming success', async () => {
    mockedBulkLabel.mockRejectedValueOnce(new Error('bulk failed'))
    const wrapper = await mountView()
    await wrapper.get('[data-test="search-bar"]').trigger('submit')
    await flushPromises()
    await wrapper.get('[aria-label="Select Starbucks Coffee"]').setValue(true)
    await wrapper.get('[data-test="set-label"]').trigger('click')
    await wrapper.get('[data-test="label-choice-none"] input').setValue(true)
    await wrapper.get('[data-test="confirm-label"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-test="search-error"]').text()).toContain('bulk failed')
    expect(wrapper.find('[data-test="label-modal"]').exists()).toBe(true)
  })

  it('cancels the Set label modal without a mutation', async () => {
    const wrapper = await mountView()
    await wrapper.get('[data-test="search-bar"]').trigger('submit')
    await flushPromises()
    await wrapper.get('[aria-label="Select Starbucks Coffee"]').setValue(true)
    await wrapper.get('[data-test="set-label"]').trigger('click')
    await wrapper.get('[data-test="cancel-label"]').trigger('click')
    expect(mockedBulkLabel).not.toHaveBeenCalled()
  })

  it('pre-selects the uniform label of the selected rows and clears stale choices', async () => {
    const wrapper = await mountView()
    await wrapper.get('[data-test="search-bar"]').trigger('submit')
    await flushPromises()
    await wrapper.get('[aria-label="Select Starbucks Coffee"]').setValue(true)
    await wrapper.get('[data-test="set-label"]').trigger('click')
    await flushPromises()
    const dining = () => wrapper.get('[data-test="label-choice-9"] input').element
    expect(dining()).toHaveProperty('checked', true)
    expect(wrapper.find('[data-test="label-modal-mixed"]').exists()).toBe(false)
    // Re-applying the current label is no change, so Confirm stays disabled.
    expect(
      wrapper.get('[data-test="confirm-label"]').attributes('disabled'),
    ).toBeDefined()

    await wrapper.get('[data-test="label-choice-none"] input').setValue(true)
    await wrapper.get('[data-test="cancel-label"]').trigger('click')
    await wrapper.get('[data-test="set-label"]').trigger('click')
    await flushPromises()
    expect(dining()).toHaveProperty('checked', true)
  })

  it('runs the filters another page handed it, once, on arrival (#0195)', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useLedgerSearchStore()
    store.applyFilters({ dateRange: '30_days', labelName: 'dining' })

    const wrapper = mount(LedgerSearchView, { global: { plugins: [pinia] } })
    await flushPromises()

    const dates = resolveLedgerSearchDateRange('30_days')
    expect(mockedSearch).toHaveBeenCalledWith({
      q: undefined,
      account_id: undefined,
      date_from: dates.dateFrom,
      date_to: dates.dateTo,
      amount_min: undefined,
      amount_max: undefined,
      kind: undefined,
      label: 'dining',
      limit: 100,
    })
    // The request is consumed, so returning to the page does not re-run it.
    expect(store.pendingRun).toBe(false)
    wrapper.unmount()

    mockedSearch.mockClear()
    mount(LedgerSearchView, { global: { plugins: [pinia] } })
    await flushPromises()
    expect(mockedSearch).not.toHaveBeenCalled()
  })
})
