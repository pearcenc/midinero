import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import OccurrencesDialog from '@/components/OccurrencesDialog.vue'
import { listOccurrences, setOccurrenceAmounts } from '@/api/recurring'

import type { RecurringGridRow, RecurringOccurrences } from '@/api/types'

vi.mock('@/api/recurring', () => ({
  listOccurrences: vi.fn(),
  setOccurrenceAmounts: vi.fn(),
}))

const bill: RecurringGridRow = {
  budget_only: false,
  id: 7,
  kind: 'bill',
  payee: 'Acme Electric',
  payee_id: 1,
  account_id: 1,
  account_name: 'Checking',
  amount: '120.00',
  frequency: 'monthly',
  frequency_label: 'Monthly',
  next_date: '2026-10-01',
  remaining_count: null,
  memo: null,
  active: true,
  label: { id: 3, name: 'utilities', color: '#2563eb', spending_visible: true },
  due_date: '2026-10-01',
  occurrence_status: 'pending',
  scheduled_amount: '120.00',
  amount_overridden: false,
  overdue_days: 0,
  last_posted: null,
  liveness: 'active',
}

function monthly(count: number): string[] {
  return Array.from({ length: count }, (_, i) => {
    const year = 2026 + Math.floor((9 + i) / 12)
    const month = ((9 + i) % 12) + 1
    return `${year}-${String(month).padStart(2, '0')}-01`
  })
}

function occurrences(overrides: Record<string, string> = {}): RecurringOccurrences {
  return {
    item_id: 7,
    series_amount: '120.00',
    occurrences: monthly(24).map((due, i) => ({
      due_date: due,
      amount: overrides[due] ?? '120.00',
      overridden: due in overrides,
      pending: i === 0,
    })),
  }
}

function mountDialog(row: RecurringGridRow = bill) {
  return mount(OccurrencesDialog, {
    props: { open: true, row },
    global: { plugins: [createPinia()], stubs: { teleport: true } },
  })
}

describe('OccurrencesDialog', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetAllMocks()
    vi.mocked(listOccurrences).mockResolvedValue(
      occurrences({ '2026-12-01': '180.00' }),
    )
    vi.mocked(setOccurrenceAmounts).mockResolvedValue(occurrences())
  })

  it('summarises the series with labels by kind', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    const summary = wrapper.find('[data-test="occurrences-summary"]')
    expect(summary.text()).toContain('Pay to')
    expect(summary.text()).toContain('Pay from')
    expect(wrapper.find('[data-test="summary-payee"]').text()).toBe('Acme Electric')
    expect(wrapper.find('[data-test="summary-account"]').text()).toBe('Checking')
    expect(wrapper.find('[data-test="summary-amount"]').text()).toBe('$120.00')
    expect(wrapper.find('[data-test="summary-label"]').text()).toContain('utilities')
    expect(wrapper.find('[data-test="summary-next-date"]').text()).toBe('2026-10-01')
    expect(wrapper.find('[data-test="summary-frequency"]').text()).toBe('Monthly')
  })

  it('labels a deposit as Receive from / Deposit to', async () => {
    const wrapper = mountDialog({ ...bill, kind: 'deposit' })
    await flushPromises()
    const summary = wrapper.find('[data-test="occurrences-summary"]').text()
    expect(summary).toContain('Receive from')
    expect(summary).toContain('Deposit to')
  })

  it('lists 24 read-only dates with prefilled amounts and marks the override', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    expect(listOccurrences).toHaveBeenCalledWith(7)
    const rows = wrapper.findAll('[data-test="occurrence-row"]')
    expect(rows).toHaveLength(24)
    expect(rows[0].find('[data-test="occurrence-date"]').text()).toContain('2026-10-01')
    expect(rows[0].find('[data-test="occurrence-date"] input').exists()).toBe(false)
    const december = wrapper.find('[data-test="occurrence-amount-2026-12-01"]')
    expect((december.element as HTMLInputElement).value).toBe('180.00')
    expect(rows[2].find('[data-test="overridden"]').exists()).toBe(true)
    expect(wrapper.findAll('[data-test="overridden"]')).toHaveLength(1)
  })

  it('marks an edited amount as overridden and resets it to the series amount', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    await wrapper.find('[data-test="occurrence-amount-2027-01-01"]').setValue('95.5')
    expect(wrapper.findAll('[data-test="overridden"]')).toHaveLength(2)

    await wrapper.find('[data-test="reset-2026-12-01"]').trigger('click')
    const december = wrapper.find('[data-test="occurrence-amount-2026-12-01"]')
    expect((december.element as HTMLInputElement).value).toBe('120.00')
    expect(wrapper.findAll('[data-test="overridden"]')).toHaveLength(1)
  })

  it('saves every changed row in one request, clearing a reset one', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    await wrapper.find('[data-test="occurrence-amount-2027-01-01"]').setValue('95.5')
    await wrapper.find('[data-test="occurrence-amount-2027-03-01"]').setValue('130')
    await wrapper.find('[data-test="reset-2026-12-01"]').trigger('click')
    await wrapper.find('[data-test="occurrences-form"]').trigger('submit')
    await flushPromises()

    expect(setOccurrenceAmounts).toHaveBeenCalledTimes(1)
    expect(setOccurrenceAmounts).toHaveBeenCalledWith(7, [
      { due_date: '2026-12-01', amount: null },
      { due_date: '2027-01-01', amount: '95.5' },
      { due_date: '2027-03-01', amount: '130' },
    ])
    expect(wrapper.emitted('saved')).toHaveLength(1)
    expect(wrapper.emitted('update:open')).toEqual([[false]])
  })

  it('closes without a request when nothing changed', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    await wrapper.find('[data-test="occurrences-form"]').trigger('submit')
    await flushPromises()
    expect(setOccurrenceAmounts).not.toHaveBeenCalled()
    expect(wrapper.emitted('update:open')).toEqual([[false]])
  })

  it('Cancel writes nothing', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    await wrapper.find('[data-test="occurrence-amount-2027-01-01"]').setValue('95.5')
    await wrapper.find('[data-test="occurrences-cancel"]').trigger('click')
    expect(setOccurrenceAmounts).not.toHaveBeenCalled()
    expect(wrapper.emitted('update:open')).toEqual([[false]])
    expect(wrapper.emitted('saved')).toBeUndefined()
  })

  it.each([['0'], ['-4'], ['1.005'], ['']])(
    'refuses the non-positive or over-precise amount %j',
    async (value) => {
      const wrapper = mountDialog()
      await flushPromises()
      await wrapper.find('[data-test="occurrence-amount-2027-01-01"]').setValue(value)
      await wrapper.find('[data-test="occurrences-form"]').trigger('submit')
      await flushPromises()
      expect(setOccurrenceAmounts).not.toHaveBeenCalled()
      expect(wrapper.find('[data-test="occurrences-error"]').text()).toContain(
        'positive',
      )
    },
  )

  it('lists only what a finite series has left', async () => {
    vi.mocked(listOccurrences).mockResolvedValue({
      ...occurrences(),
      occurrences: occurrences().occurrences.slice(0, 3),
    })
    const wrapper = mountDialog({ ...bill, remaining_count: 3 })
    await flushPromises()
    expect(wrapper.findAll('[data-test="occurrence-row"]')).toHaveLength(3)
  })

  it('surfaces a save error and stays open', async () => {
    vi.mocked(setOccurrenceAmounts).mockRejectedValue(new Error('not one of'))
    const wrapper = mountDialog()
    await flushPromises()
    await wrapper.find('[data-test="occurrence-amount-2027-01-01"]').setValue('95.5')
    await wrapper.find('[data-test="occurrences-form"]').trigger('submit')
    await flushPromises()
    expect(wrapper.find('[data-test="occurrences-error"]').text()).toBe('not one of')
    expect(wrapper.emitted('update:open')).toBeUndefined()
  })
})
