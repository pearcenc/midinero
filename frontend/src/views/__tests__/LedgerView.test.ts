import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { getHelocDetail, listAccounts } from '@/api/accounts'
import { fetchLedger, type LedgerPageQuery } from '@/api/ledger'
import { bulkSetSearchLabel } from '@/api/ledgerSearch'
import { listLabels } from '@/api/recurring'
import type { LedgerEntry, LedgerPage } from '@/api/types'
import { useDataSyncStore } from '@/stores/dataSync'
import LedgerView from '@/views/LedgerView.vue'

vi.mock('@/api/accounts', () => ({
  listAccounts: vi.fn(),
  createAccount: vi.fn(),
  deleteAccount: vi.fn(),
  getHelocDetail: vi.fn(),
  saveHelocSnapshot: vi.fn(),
}))

vi.mock('@/api/ledger', () => ({
  fetchLedger: vi.fn(),
  createLedgerEntry: vi.fn(),
  updateLedgerEntry: vi.fn(),
  deleteLedgerEntry: vi.fn(),
}))

vi.mock('@/api/ledgerSearch', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/ledgerSearch')>()),
  bulkSetSearchLabel: vi.fn(),
}))

vi.mock('@/api/recurring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/recurring')>()),
  listLabels: vi
    .fn()
    .mockResolvedValue([
      { id: 7, name: 'Groceries', color: '#2563eb', spending_visible: true, usage: 0 },
    ]),
}))

const entry = (id: number): LedgerEntry => ({
  id,
  date: '2026-01-01',
  amount: '1.00',
  payee: `Payee ${id}`,
  memo: null,
  check_num: null,
  source: 'manual',
  status: 'manual',
  match_state: 'no_match',
  running_balance: '1.00',
  original_amount: null,
  original_date: null,
  original_payee: null,
  original_memo: null,
  original_check_num: null,
  original_fitid: null,
})

const accounts = [
  {
    id: 1,
    name: 'Account 1',
    kind: 'checking',
    institution_name: null,
    opening_balance: '0',
    current_balance: '0',
  },
  {
    id: 2,
    name: 'Account 2',
    kind: 'checking',
    institution_name: null,
    opening_balance: '0',
    current_balance: '0',
  },
]

interface LedgerVM {
  entries: { id: number }[]
  prevCursor: string | null
  loadOlder: () => Promise<void>
}

const vmOf = (wrapper: ReturnType<typeof mount>) => wrapper.vm as unknown as LedgerVM

/** Build a page of entries with dates derived from their ids (so cursors parse). */
const datedEntry = (id: number) => ({
  ...entry(id),
  date: `2026-05-${String(id % 28).padStart(2, '0')}`,
})

describe('LedgerView', () => {
  beforeEach(() => {
    vi.mocked(listAccounts).mockResolvedValue(accounts as never)
    vi.mocked(fetchLedger).mockClear()
    vi.mocked(getHelocDetail).mockClear()
    vi.mocked(bulkSetSearchLabel).mockResolvedValue({ updated_count: 1 })
    vi.mocked(listLabels).mockResolvedValue([
      { id: 7, name: 'Groceries', color: '#2563eb', spending_visible: true, usage: 0 },
    ])
    vi.mocked(fetchLedger).mockImplementation(async (accountId: number) => ({
      account_id: accountId,
      balance_before: '0',
      entries: [entry(accountId * 100)],
      prev_cursor: null,
      next_cursor: null,
    }))
  })

  it('loads the ledger for the initial account id from the shared store', async () => {
    const wrapper = mount(LedgerView, {
      props: { id: '1' },
      global: { plugins: [createPinia()] },
    })
    await flushPromises()

    expect(wrapper.find('h1').text()).toBe('Account 1')
    expect(wrapper.text()).toContain('Payee 100')
  })

  it('shows the HELOC summary above the ledger for a HELOC account', async () => {
    vi.mocked(listAccounts).mockResolvedValue([
      {
        id: 7,
        name: 'Home Equity Line',
        kind: 'heloc',
        institution_name: null,
        opening_balance: '-41750.00',
        current_balance: '-42500.00',
        credit_limit: '100000.00',
        interest_rate: '7.375',
      },
    ] as never)
    vi.mocked(getHelocDetail).mockResolvedValue({
      account: {
        id: 7,
        name: 'Home Equity Line',
        kind: 'heloc',
        credit_limit: '100000.00',
        interest_rate: '7.375',
      },
      derived: {
        balance: '-42500.00',
        amount_owed: '42500.00',
        account_credit: '0.00',
        available_credit: '57500.00',
        utilization_percent: '42.500',
      },
      snapshot: null,
      snapshot_stale: false,
      stale_after_days: 45,
    } as never)

    const wrapper = mount(LedgerView, {
      props: { id: '7' },
      global: { plugins: [createPinia()] },
    })
    await flushPromises()

    expect(wrapper.find('[data-test="heloc-summary"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="heloc-balance"]').text()).toBe('-$42,500.00')
    // The transaction history is still there — the summary sits above it.
    expect(wrapper.find('[data-test="ledger-view"]').exists()).toBe(true)
  })

  it('leaves a non-HELOC account page unchanged', async () => {
    const wrapper = mount(LedgerView, {
      props: { id: '1' },
      global: { plugins: [createPinia()] },
    })
    await flushPromises()

    expect(wrapper.find('[data-test="heloc-summary"]').exists()).toBe(false)
    expect(getHelocDetail).not.toHaveBeenCalled()
  })

  it('reloads the ledger when the account id prop changes', async () => {
    const wrapper = mount(LedgerView, {
      props: { id: '1' },
      global: { plugins: [createPinia()] },
    })
    await flushPromises()
    expect(wrapper.find('h1').text()).toBe('Account 1')

    await wrapper.setProps({ id: '2' })
    await flushPromises()

    expect(wrapper.find('h1').text()).toBe('Account 2')
    expect(wrapper.text()).toContain('Payee 200')
    expect(wrapper.text()).not.toContain('Payee 100')
  })

  it('clears stale rows and shows the loading overlay on account switch', async () => {
    const wrapper = mount(LedgerView, {
      props: { id: '1' },
      global: { plugins: [createPinia()] },
    })
    await flushPromises()

    // Hold the next account's fetch pending so we can observe the in-flight state.
    vi.mocked(fetchLedger).mockReturnValueOnce(
      new Promise(() => {}) as ReturnType<typeof fetchLedger>,
    )

    await wrapper.setProps({ id: '2' })
    await Promise.resolve()

    // The previous account's rows are dropped immediately and the overlay shows.
    expect(vmOf(wrapper).entries).toEqual([])
    expect(wrapper.find('[data-test="lv-loading"]').exists()).toBe(true)
  })

  it('only fetches the newest window on open — it never pages the whole ledger', async () => {
    const wrapper = mount(LedgerView, {
      props: { id: '1' },
      global: { plugins: [createPinia()] },
    })
    await flushPromises()

    expect(fetchLedger).toHaveBeenCalledTimes(1)
    const call = vi.mocked(fetchLedger).mock.calls[0]
    // The tail request carries no before/after cursor, capped at the initial
    // page size — proving the view does not page the whole ledger on open.
    expect(call[1]).toEqual({ limit: 100 })
    expect(vmOf(wrapper).entries.length).toBeLessThanOrEqual(100)
  })

  it('pages older rows on demand and never removes previously loaded rows', async () => {
    // Server holds 250 ascending rows (id 1..250, oldest..newest). The mock
    // maps the before-cursor to the 100 rows strictly older than it.
    const ids = Array.from({ length: 250 }, (_, i) => i + 1)
    const idsToDate = (id: number) => `2026-05-${String(id % 28).padStart(2, '0')}`
    const cursor = (id: number) => `${idsToDate(id)}:${id}`

    vi.mocked(fetchLedger).mockImplementation(
      async (_accountId: number, query?: LedgerPageQuery) => {
        if (query?.before) {
          const beforeId = Number(query.before.split(':')[1])
          const batch = ids.filter((id) => id < beforeId).slice(-100)
          return {
            account_id: 1,
            balance_before: '0',
            entries: batch.map(datedEntry),
            prev_cursor: batch.length && batch[0] !== 1 ? cursor(batch[0]) : null,
            next_cursor: null,
          }
        }
        const tail = ids.slice(-100)
        return {
          account_id: 1,
          balance_before: '0',
          entries: tail.map(datedEntry),
          prev_cursor: cursor(tail[0]),
          next_cursor: null,
        }
      },
    )

    const wrapper = mount(LedgerView, {
      props: { id: '1' },
      global: { plugins: [createPinia()] },
    })
    await flushPromises()

    // Open: the 100 newest rows (151..250).
    expect(vmOf(wrapper).entries.length).toBe(100)
    expect(vmOf(wrapper).entries[0].id).toBe(151)
    expect(vmOf(wrapper).entries[99].id).toBe(250)

    // Scroll up once: prepends the next 100 older rows, nothing removed.
    await vmOf(wrapper).loadOlder()
    await flushPromises()
    expect(vmOf(wrapper).entries.length).toBe(200)
    expect(vmOf(wrapper).entries[0].id).toBe(51)
    expect(vmOf(wrapper).entries[199].id).toBe(250)

    // Scroll up all the way: 250 rows total, still nothing removed, and the
    // older edge is exhausted (no cursor left to page).
    await vmOf(wrapper).loadOlder()
    await flushPromises()
    const entries = vmOf(wrapper).entries
    expect(entries.length).toBe(250)
    expect(entries[0].id).toBe(1)
    expect(entries[entries.length - 1].id).toBe(250)
    expect(vmOf(wrapper).prevCursor).toBeNull()
  })

  it('does not load again on first render from the revision watcher (AC.6)', async () => {
    const pinia = createPinia()
    const dataSync = useDataSyncStore(pinia)
    const before = dataSync.database
    mount(LedgerView, {
      props: { id: '1' },
      global: { plugins: [pinia] },
    })
    await flushPromises()
    expect(dataSync.database).toBe(before)
    // Only the onMounted loadTail ran — the watcher must not double-fire.
    expect(vi.mocked(fetchLedger)).toHaveBeenCalledTimes(1)
  })

  it('refreshes the visible ledger on a database revision (AC.6)', async () => {
    const pinia = createPinia()
    mount(LedgerView, {
      props: { id: '1' },
      global: { plugins: [pinia] },
    })
    await flushPromises()
    const callsAfterMount = vi.mocked(fetchLedger).mock.calls.length

    const dataSync = useDataSyncStore()
    dataSync.database = dataSync.database + 1
    await flushPromises()

    expect(vi.mocked(fetchLedger).mock.calls.length).toBeGreaterThan(callsAfterMount)
  })

  it('pages from the refreshed cursor when scrolling during a live read', async () => {
    const pinia = createPinia()
    const first = {
      account_id: 1,
      balance_before: '0',
      entries: Array.from({ length: 100 }, (_, index) => entry(100 + index)),
      prev_cursor: 'old',
      next_cursor: null,
    }
    let finish!: (page: LedgerPage) => void
    vi.mocked(fetchLedger)
      .mockResolvedValueOnce(first)
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finish = resolve
          }),
      )
      .mockResolvedValueOnce({ ...first, entries: [entry(90)], prev_cursor: null })
    const wrapper = mount(LedgerView, {
      props: { id: '1' },
      global: { plugins: [pinia] },
    })
    await flushPromises()
    useDataSyncStore(pinia).database++
    await flushPromises()
    const paging = vmOf(wrapper).loadOlder()
    expect(fetchLedger).toHaveBeenCalledTimes(2)

    const refreshed = Array.from({ length: 100 }, (_, index) => entry(102 + index))
    finish({ ...first, entries: refreshed, prev_cursor: 'fresh' })
    await paging
    expect(fetchLedger).toHaveBeenLastCalledWith(1, { before: 'fresh', limit: 100 })
    expect(vmOf(wrapper).entries.map(({ id }) => id)).toEqual([
      90,
      ...refreshed.map(({ id }) => id),
    ])
  })

  it('sets one label on individually checked ledger rows', async () => {
    const wrapper = mount(LedgerView, {
      props: { id: '1' },
      global: { plugins: [createPinia()] },
    })
    await flushPromises()

    expect(wrapper.find('[data-test="lv-header"] input').exists()).toBe(false)
    await wrapper.get('[data-test="select-entry-100"]').setValue(true)
    await wrapper.get('[data-test="set-label"]').trigger('click')
    // The unlabelled row pre-selects [No Label].
    expect(wrapper.get('[data-test="label-choice-none"] input').element).toHaveProperty(
      'checked',
      true,
    )
    await wrapper.get('[data-test="label-choice-7"] input').setValue(true)
    await wrapper.get('[data-test="confirm-label"]').trigger('click')
    await flushPromises()

    expect(bulkSetSearchLabel).toHaveBeenCalledWith({ entry_ids: [100], label_id: 7 })
    expect(wrapper.find('[data-test="label-modal"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="set-label"]').exists()).toBe(false)
    expect(wrapper.get('[data-test="entry-label"]').text()).toContain('Groceries')
  })

  it('changes only the clicked label while preserving checked rows', async () => {
    vi.mocked(bulkSetSearchLabel).mockClear()
    vi.mocked(fetchLedger).mockResolvedValue({
      account_id: 1,
      balance_before: '0',
      entries: [
        {
          ...entry(100),
          label_id: 7,
          label: { id: 7, name: 'Groceries', color: '#2563eb', spending_visible: true },
        },
        entry(101),
      ],
      prev_cursor: null,
      next_cursor: null,
    })
    const wrapper = mount(LedgerView, {
      props: { id: '1' },
      global: { plugins: [createPinia()] },
    })
    await flushPromises()
    await wrapper.get('[data-test="select-entry-101"]').setValue(true)
    await wrapper.get('[data-test="edit-label-100"]').trigger('click')
    expect(wrapper.get('[data-test="label-modal"] h2').text()).toContain(
      '1 transaction',
    )
    expect(wrapper.get('[data-test="label-choice-7"] input').element).toHaveProperty(
      'checked',
      true,
    )
    expect(wrapper.get('[data-test="field-payee"]').element).toHaveProperty('value', '')
    await wrapper.get('[data-test="label-choice-none"] input').setValue(true)
    await wrapper.get('[data-test="confirm-label"]').trigger('click')
    await flushPromises()
    expect(bulkSetSearchLabel).toHaveBeenCalledExactlyOnceWith({
      entry_ids: [100],
      label_id: null,
    })
    expect(wrapper.get('[data-test="edit-label-100"]').text()).toBe('No label')
    expect(wrapper.get('[data-test="select-entry-101"]').element).toHaveProperty(
      'checked',
      true,
    )
    await wrapper.get('[data-test="edit-label-100"]').trigger('click')
    await wrapper.get('[data-test="label-choice-7"] input').setValue(true)
    await wrapper.get('[data-test="cancel-label"]').trigger('click')
    expect(bulkSetSearchLabel).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('orders Set label choices by usage, then name', async () => {
    vi.mocked(listLabels).mockResolvedValue([
      { id: 7, name: 'Low', color: '#2563eb', spending_visible: true, usage: 1 },
      { id: 8, name: 'Zulu', color: '#7c3aed', spending_visible: true, usage: 5 },
      { id: 9, name: 'Alpha', color: '#059669', spending_visible: true, usage: 5 },
    ])
    const wrapper = mount(LedgerView, {
      props: { id: '1' },
      global: { plugins: [createPinia()] },
    })
    await flushPromises()
    await wrapper.get('[data-test="select-entry-100"]').setValue(true)
    await wrapper.get('[data-test="set-label"]').trigger('click')

    expect(wrapper.findAll('.label-choice').map((choice) => choice.text())).toEqual([
      '[No Label]',
      'Alpha',
      'Zulu',
      'Low',
    ])
  })
})
