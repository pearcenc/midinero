import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import BillsView from '@/views/BillsView.vue'
import {
  deleteRecurring,
  enterRecurring,
  listFrequencies,
  listOccurrences,
  listLabels,
  listRecurring,
  skipRecurring,
  updateRecurring,
} from '@/api/recurring'
import { listAccounts } from '@/api/accounts'
import { useIdentityStore } from '@/stores/identity'

import type { RecurringGridRow } from '@/api/types'

vi.mock('@/api/recurring', () => ({
  listRecurring: vi.fn(),
  createRecurring: vi.fn(),
  updateRecurring: vi.fn(),
  deleteRecurring: vi.fn(),
  skipRecurring: vi.fn(),
  enterRecurring: vi.fn(),
  listOccurrences: vi.fn(),
  setOccurrenceAmounts: vi.fn(),
  listFrequencies: vi.fn(),
  getOverrideImpact: vi.fn(),
  listPayees: vi.fn(),
  listLabels: vi.fn(),
}))

vi.mock('@/api/accounts', () => ({
  listAccounts: vi.fn(),
}))

const bill: RecurringGridRow = {
  budget_only: false,
  id: 1,
  kind: 'bill',
  payee: 'Acme Electric',
  payee_id: 1,
  account_id: 1,
  account_name: 'Checking',
  amount: '85.25',
  frequency: 'monthly',
  frequency_label: 'Monthly',
  next_date: '2026-02-15',
  remaining_count: null,
  memo: null,
  active: true,
  label: null,
  due_date: '2026-02-15',
  occurrence_status: 'pending',
  scheduled_amount: '85.25',
  amount_overridden: false,
  overdue_days: 5,
  last_posted: '2026-01-10',
  liveness: 'active',
}

const deposit: RecurringGridRow = {
  budget_only: false,
  id: 2,
  kind: 'deposit',
  payee: 'Example University',
  payee_id: 2,
  account_id: 1,
  account_name: 'Checking',
  amount: '1500.00',
  frequency: 'biweekly',
  frequency_label: 'Every other week',
  next_date: '2026-03-01',
  remaining_count: null,
  memo: null,
  active: true,
  label: null,
  due_date: '2026-03-01',
  occurrence_status: 'pending',
  scheduled_amount: '1500.00',
  amount_overridden: false,
  overdue_days: 0,
  last_posted: null,
  liveness: 'active',
}

const accounts = [
  {
    id: 1,
    name: 'Checking',
    kind: 'checking',
    institution_name: null,
    opening_balance: '0',
    current_balance: '0',
  },
]

function mountView() {
  return mount(BillsView, {
    global: { plugins: [createPinia()], stubs: { teleport: true } },
  })
}

function rowNames(wrapper: ReturnType<typeof mountView>): string[] {
  return wrapper
    .findAll('[data-test="bills-row"]')
    .map((r) => r.find('[data-test="payee-name"]').text())
}

describe('BillsView', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetAllMocks()
    vi.mocked(listRecurring).mockResolvedValue([bill, deposit])
    vi.mocked(listAccounts).mockResolvedValue(accounts as never)
    vi.mocked(listLabels).mockResolvedValue([
      { id: 10, name: 'utilities', color: '#2563eb', spending_visible: true, usage: 1 },
    ])
  })

  it('changes only the clicked schedule label without selecting the row', async () => {
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-test="edit-label-1"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-test="label-modal"]').text()).toContain(
      'Set label for 1 transaction',
    )
    expect(wrapper.find('.grid-row.selected').exists()).toBe(false)
    expect(
      (wrapper.get('[data-test="label-choice-none"] input').element as HTMLInputElement)
        .checked,
    ).toBe(true)
    vi.mocked(listRecurring).mockResolvedValue([
      {
        ...bill,
        label: { id: 10, name: 'utilities', color: '#2563eb', spending_visible: true },
      },
      deposit,
    ])
    await wrapper.get('[data-test="label-choice-10"] input').setValue(true)
    await wrapper.get('[data-test="confirm-label"]').trigger('click')
    await flushPromises()

    expect(updateRecurring).toHaveBeenCalledExactlyOnceWith(1, { label_id: 10 })
    expect(wrapper.find('[data-test="label-modal"]').exists()).toBe(false)
    expect(wrapper.get('[data-test="edit-label-1"]').text()).toBe('utilities')
    expect(wrapper.get('[data-test="edit-label-2"]').text()).toBe('No label')
  })

  it('preselects the current label and allows clearing it', async () => {
    vi.mocked(listRecurring).mockResolvedValue([
      {
        ...bill,
        label: { id: 10, name: 'utilities', color: '#2563eb', spending_visible: true },
      },
    ])
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-test="edit-label-1"]').trigger('click')
    await flushPromises()
    expect(
      (wrapper.get('[data-test="label-choice-10"] input').element as HTMLInputElement)
        .checked,
    ).toBe(true)
    await wrapper.get('[data-test="label-choice-none"] input').setValue(true)
    await wrapper.get('[data-test="confirm-label"]').trigger('click')
    await flushPromises()
    expect(updateRecurring).toHaveBeenCalledExactlyOnceWith(1, { label_id: null })
  })

  it('keeps the selector open on save failure and allows cancelling', async () => {
    vi.mocked(updateRecurring).mockRejectedValue(new Error('Could not save label'))
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-test="edit-label-1"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-test="label-choice-10"] input').setValue(true)
    await wrapper.get('[data-test="confirm-label"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-test="bills-error"]').text()).toBe('Could not save label')
    expect(wrapper.find('[data-test="label-modal"]').exists()).toBe(true)
    await wrapper.get('[data-test="cancel-label"]').trigger('click')
    expect(wrapper.find('[data-test="label-modal"]').exists()).toBe(false)
    expect(wrapper.get('[data-test="edit-label-1"]').text()).toBe('No label')
  })

  it('does not offer label editing to read-only viewers', async () => {
    const wrapper = mountView()
    useIdentityStore().role = 'ReadOnly'
    await flushPromises()
    expect(wrapper.find('[data-test="edit-label-1"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="label-modal"]').exists()).toBe(false)
    expect(listLabels).not.toHaveBeenCalled()
  })

  it('renders the summary and grid rows with signed amounts and labels', async () => {
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.find('[data-test="bills-summary"]').text()).toContain('2 active')
    expect(wrapper.findAll('[data-test="bills-row"]')).toHaveLength(2)

    const first = wrapper.findAll('[data-test="bills-row"]')[0]
    expect(first.find('[data-test="payee-name"]').text()).toBe('Acme Electric')
    expect(first.find('.freq').text()).toBe('Monthly')
    // Bills are signed negative and have no "Receive from" badge.
    expect(first.find('[data-test="receive-from"]').exists()).toBe(false)
    expect(first.text()).toContain('-$85.25')
    expect(first.find('.last-paid').text()).toBe('2026-01-10')

    const second = wrapper.findAll('[data-test="bills-row"]')[1]
    expect(second.find('[data-test="payee-name"]').text()).toBe('Example University')
    expect(second.find('.freq').text()).toBe('Every other week')
    expect(second.find('[data-test="receive-from"]').exists()).toBe(true)
    expect(second.text()).toContain('+$1,500.00')
  })

  it('defaults to Due Date ascending (soonest due first)', async () => {
    const wrapper = mountView()
    await flushPromises()
    // Acme Electric due 2026-02-15 sorts before Example University due 2026-03-01.
    expect(rowNames(wrapper)).toEqual(['Acme Electric', 'Example University'])
  })

  it('renders Due Date after Frequency and sorts by it both ways', async () => {
    const wrapper = mountView()
    await flushPromises()

    const headers = wrapper.findAll('.head-cell.sort').map((h) => h.text().trim())
    expect(headers.slice(0, 5)).toEqual([
      'Payee',
      'Type',
      'Amount',
      'Frequency',
      'Due Date',
    ])

    // A click on the (already-active) Due Date header flips to descending.
    await wrapper.find('[data-test="sort-due_date"]').trigger('click')
    expect(rowNames(wrapper)).toEqual(['Example University', 'Acme Electric'])
  })

  it('marks overdue rows with a red date and (n days overdue)', async () => {
    const wrapper = mountView()
    await flushPromises()

    const utilityRow = wrapper
      .findAll('[data-test="bills-row"]')
      .find((r) => r.find('[data-test="payee-name"]').text() === 'Acme Electric')

    const due = utilityRow!.find('[data-test="due"]')
    expect(due.classes()).toContain('overdue')
    expect(due.text()).toContain('2026-02-15')
    expect(due.text()).toContain('(5 days overdue)')
  })

  it('sorts by payee both ways on header click', async () => {
    const wrapper = mountView()
    await flushPromises()

    await wrapper.find('[data-test="sort-payee"]').trigger('click')
    expect(rowNames(wrapper)).toEqual(['Acme Electric', 'Example University'])

    await wrapper.find('[data-test="sort-payee"]').trigger('click')
    expect(rowNames(wrapper)).toEqual(['Example University', 'Acme Electric'])
  })

  it('deletes a series after confirmation (soft delete)', async () => {
    vi.mocked(deleteRecurring).mockResolvedValue(undefined)
    const wrapper = mountView()
    await flushPromises()

    const depositRow = wrapper
      .findAll('[data-test="bills-row"]')
      .find((r) => r.find('[data-test="payee-name"]').text() === 'Example University')
    await depositRow!.find('[data-test="delete-row"]').trigger('click')
    await flushPromises()

    const dialog = wrapper.find('[data-test="confirm-dialog"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.text()).toContain('Example University')

    await wrapper.find('[data-test="confirm-ok"]').trigger('click')
    await flushPromises()

    expect(deleteRecurring).toHaveBeenCalledWith(2)
  })

  it('skips all overdue occurrences from the skip dialog', async () => {
    vi.mocked(skipRecurring).mockResolvedValue(bill)
    const wrapper = mountView()
    await flushPromises()

    const utilityRow = wrapper
      .findAll('[data-test="bills-row"]')
      .find((r) => r.find('[data-test="payee-name"]').text() === 'Acme Electric')
    await utilityRow!.find('[data-test="skip-row"]').trigger('click')
    await flushPromises()

    const dialog = wrapper.find('[data-test="skip-dialog"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.text()).toContain('Acme Electric')

    await wrapper.find('[data-test="skip-overdue"] input').setValue('overdue')
    await wrapper.find('[data-test="skip-confirm"]').trigger('click')
    await flushPromises()

    expect(skipRecurring).toHaveBeenCalledWith(1, 'overdue')
  })

  it('opens the enter-in-ledger dialog from the Enter action', async () => {
    vi.mocked(enterRecurring).mockResolvedValue({
      ...bill,
      due_date: '2026-03-15',
    } as never)
    const wrapper = mountView()
    await flushPromises()

    const utilityRow = wrapper
      .findAll('[data-test="bills-row"]')
      .find((r) => r.find('[data-test="payee-name"]').text() === 'Acme Electric')
    await utilityRow!.find('[data-test="enter-row"]').trigger('click')
    await flushPromises()

    const dialog = wrapper.find('[data-test="enter-dialog"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.text()).toContain('Acme Electric')
    // Date prefills to the oldest due date.
    expect(
      (dialog.find('[data-test="enter-date"]').element as HTMLInputElement).value,
    ).toBe('2026-02-15')

    await dialog.find('[data-test="enter-form"]').trigger('submit')
    await flushPromises()

    expect(enterRecurring).toHaveBeenCalledWith(
      1,
      expect.objectContaining({ date: '2026-02-15', amount: '85.25' }),
    )
  })

  it('shares one auto-sized track list between header and rows', async () => {
    const wrapper = mountView()
    await flushPromises()

    const head = wrapper.find('[data-test="grid-head"]').element as HTMLElement
    const row = wrapper.find('[data-test="bills-row"]').element as HTMLElement
    // Header and rows share the same track list so columns line up.
    const expected =
      'minmax(180px, 2fr) 110px minmax(140px, 1fr) 110px minmax(120px, 1fr) minmax(64px, 1fr) minmax(64px, 1fr) minmax(64px, 1fr) minmax(100px, 1fr) 260px 36px'
    expect(head.style.gridTemplateColumns).toBe(expected)
    expect(row.style.gridTemplateColumns).toBe(expected)
  })

  it('renders a non-sortable Label column after Type in the header', async () => {
    const wrapper = mountView()
    await flushPromises()

    const head = wrapper.find('[data-test="grid-head"]')
    // The Label header is plain text (not a .head-cell.sort button).
    const labelHead = head
      .findAll('.head-cell')
      .find((c) => c.text().trim() === 'Label')
    expect(labelHead).toBeTruthy()
    expect(labelHead!.classes()).not.toContain('sort')

    // Sorting buttons still enumerate exactly the sortable columns.
    const sortHeaders = head.findAll('.head-cell.sort').map((h) => h.text().trim())
    expect(sortHeaders).toEqual([
      'Payee',
      'Type',
      'Amount',
      'Frequency',
      'Due Date',
      'Last paid',
      'Account',
      'Memo',
    ])
  })

  it('renders one label pill for a row in the Label column', async () => {
    const labelledBill: RecurringGridRow = {
      ...bill,
      label: { id: 10, name: 'utilities', color: '#2563eb', spending_visible: true },
    }
    vi.mocked(listRecurring).mockResolvedValue([labelledBill, deposit])
    const wrapper = mountView()
    await flushPromises()

    const [first, second] = wrapper.findAll('[data-test="bills-row"]')
    const pills = first.findAll('[data-test="row-label"] .label-pill')
    expect(pills).toHaveLength(1)
    expect(pills[0].text()).toBe('utilities')
    // jsdom serializes hex colors as rgb(); #2563eb -> rgb(37,99,235) on the
    // inline style (text + border).
    expect(pills[0].attributes('style')).toContain('rgb(37, 99, 235)')
    expect(second.findAll('[data-test="row-label"] .label-pill')).toHaveLength(0)
  })

  it("stripes alternate rows with the ledger's alt tint by render index", async () => {
    const wrapper = mountView()
    await flushPromises()

    // Default order: Acme Electric (idx 0) then Example University (idx 1).
    const rows = wrapper.findAll('[data-test="bills-row"]')
    expect(rows).toHaveLength(2)
    expect(rows[0].classes()).toContain('grid-row--alt')
    expect(rows[1].classes()).not.toContain('grid-row--alt')

    // Parity follows render index, so re-sorting must not break it: flipping
    // to descending swaps which row carries the tint, not both or neither.
    await wrapper.find('[data-test="sort-due_date"]').trigger('click')
    const reordered = wrapper.findAll('[data-test="bills-row"]')
    expect(reordered[0].classes()).toContain('grid-row--alt')
    expect(reordered[1].classes()).not.toContain('grid-row--alt')
  })

  it('selects a row on click and applies the shared selected treatment', async () => {
    const wrapper = mountView()
    await flushPromises()

    const rows = () => wrapper.findAll('[data-test="bills-row"]')
    expect(rows()).toHaveLength(2)
    expect(rows()[0].classes()).not.toContain('selected')
    expect(rows()[1].classes()).not.toContain('selected')

    // Clicking a row body selects it (shares the ledger's selected treatment).
    await rows()[0].trigger('click')
    expect(rows()[0].classes()).toContain('selected')
    expect(rows()[1].classes()).not.toContain('selected')

    // Clicking the same row again clears the selection; clicking the other
    // row moves it instead of leaving two selected.
    await rows()[1].trigger('click')
    expect(rows()[0].classes()).not.toContain('selected')
    expect(rows()[1].classes()).toContain('selected')
  })

  it('shows each series memo in a sortable Memo column', async () => {
    vi.mocked(listRecurring).mockResolvedValue([
      { ...bill, memo: 'Autopay' },
      { ...deposit, memo: null },
    ])
    const wrapper = mountView()
    await flushPromises()

    const memos = () => wrapper.findAll('[data-test="row-memo"]').map((c) => c.text())
    expect(memos()).toEqual(['Autopay', ''])

    await wrapper.find('[data-test="sort-memo"]').trigger('click')
    expect(memos()).toEqual(['', 'Autopay'])
    await wrapper.find('[data-test="sort-memo"]').trigger('click')
    expect(memos()).toEqual(['Autopay', ''])
  })

  it('double-clicking a row opens the Edit chooser and leaves it selected', async () => {
    const wrapper = mountView()
    await flushPromises()

    const row = () => wrapper.findAll('[data-test="bills-row"]')[0]
    // A real double-click arrives as click, click, dblclick.
    await row().trigger('click')
    await row().trigger('click')
    await row().trigger('dblclick')

    expect(wrapper.find('[data-test="edit-choice-dialog"]').exists()).toBe(true)
    expect(row().classes()).toContain('selected')
  })

  it('double-clicking a row button does not open the Edit chooser', async () => {
    const wrapper = mountView()
    await flushPromises()

    await wrapper.findAll('[data-test="delete-row"]')[0].trigger('dblclick')
    expect(wrapper.find('[data-test="edit-choice-dialog"]').exists()).toBe(false)
  })

  it('double-clicking a row does nothing for a read-only viewer', async () => {
    const wrapper = mountView()
    await flushPromises()
    useIdentityStore().role = 'ReadOnly'
    await flushPromises()

    await wrapper.findAll('[data-test="bills-row"]')[0].trigger('dblclick')
    expect(wrapper.find('[data-test="edit-choice-dialog"]').exists()).toBe(false)
  })

  it('Edit opens a chooser; Edit series opens the series dialog', async () => {
    vi.mocked(listFrequencies).mockResolvedValue([])
    const wrapper = mountView()
    await flushPromises()
    await wrapper.findAll('[data-test="edit-row"]')[0].trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="edit-choice-dialog"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="recurring-dialog"]').exists()).toBe(false)

    await wrapper.find('[data-test="edit-series"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="edit-choice-dialog"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="recurring-dialog"]').text()).toContain('Edit bill')
  })

  it('Edit individual occurrences opens the occurrences dialog', async () => {
    vi.mocked(listOccurrences).mockResolvedValue({
      item_id: 1,
      series_amount: '85.25',
      occurrences: [
        { due_date: '2026-02-15', amount: '85.25', overridden: false, pending: true },
      ],
    })
    const wrapper = mountView()
    await flushPromises()
    await wrapper.findAll('[data-test="edit-row"]')[0].trigger('click')
    await wrapper.find('[data-test="edit-occurrences"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="edit-choice-dialog"]').exists()).toBe(false)
    expect(listOccurrences).toHaveBeenCalledWith(1)
    expect(wrapper.find('[data-test="occurrences-dialog"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="recurring-dialog"]').exists()).toBe(false)
  })

  it('shows an overridden next payment at its own amount, not the series amount', async () => {
    vi.mocked(listRecurring).mockResolvedValue([
      { ...bill, scheduled_amount: '180.00', amount_overridden: true },
      deposit,
    ])
    const wrapper = mountView()
    await flushPromises()
    const cell = wrapper.find('[data-test="amount-1"]')
    expect(cell.text()).toContain('-$180.00')
    expect(cell.text()).not.toContain('85.25')
    expect(wrapper.find('[data-test="amount-overridden-1"]').exists()).toBe(true)
    expect(cell.attributes('title')).toContain('series amount -$85.25')
    // The plain row has no marker and shows the series amount.
    expect(wrapper.find('[data-test="amount-overridden-2"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="amount-2"]').text()).toBe('+$1,500.00')
  })

  it('sorts the Amount column by the next payment amount', async () => {
    vi.mocked(listRecurring).mockResolvedValue([
      {
        ...bill,
        id: 1,
        payee: 'Small',
        amount: '10.00',
        scheduled_amount: '500.00',
        amount_overridden: true,
      },
      { ...bill, id: 3, payee: 'Medium', amount: '100.00', scheduled_amount: '100.00' },
    ])
    const wrapper = mountView()
    await flushPromises()
    await wrapper.find('[data-test="sort-amount"]').trigger('click')
    expect(rowNames(wrapper)).toEqual(['Medium', 'Small'])
  })

  it('shows the empty state when there are no series', async () => {
    vi.mocked(listRecurring).mockResolvedValue([])
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.find('[data-test="bills-empty"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="bills-row"]').exists()).toBe(false)
  })

  it('surfaces a load error', async () => {
    vi.mocked(listRecurring).mockRejectedValue(new Error('boom'))
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.find('[data-test="bills-error"]').text()).toContain('boom')
  })
  it('sorts all three types and never offers Enter or overdue status for allowances', async () => {
    vi.mocked(listRecurring).mockResolvedValue([
      bill,
      deposit,
      { ...bill, id: 3, payee: 'Allowance', budget_only: true },
    ])
    const wrapper = mountView()
    await flushPromises()
    const allowance = wrapper
      .findAll('[data-test="bills-row"]')
      .find((row) => row.text().includes('Allowance'))!
    expect(allowance.get('[data-test="row-type"]').text()).toBe('Budget Only')
    expect(allowance.find('[data-test="enter-row"]').exists()).toBe(false)
    expect(allowance.get('[data-test="due"]').text()).not.toContain('overdue')
    await wrapper.get('[data-test="sort-type"]').trigger('click')
    expect(rowNames(wrapper)).toEqual([
      'Acme Electric',
      'Allowance',
      'Example University',
    ])
    await wrapper.get('[data-test="sort-type"]').trigger('click')
    expect(rowNames(wrapper)).toEqual([
      'Example University',
      'Allowance',
      'Acme Electric',
    ])
    wrapper.unmount()
  })
})
