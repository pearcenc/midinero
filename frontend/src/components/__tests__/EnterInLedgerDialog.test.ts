import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import EnterInLedgerDialog from '@/components/EnterInLedgerDialog.vue'
import { enterRecurring, listLabels, listPayees, listRecurring } from '@/api/recurring'
import { listAccounts } from '@/api/accounts'

import type { RecurringGridRow } from '@/api/types'

vi.mock('@/api/recurring', () => ({
  listPayees: vi.fn(),
  createPayee: vi.fn(),
  listLabels: vi.fn(),
  createLabel: vi.fn(),
  listFrequencies: vi.fn(),
  listRecurring: vi.fn(),
  createRecurring: vi.fn(),
  updateRecurring: vi.fn(),
  deleteRecurring: vi.fn(),
  skipRecurring: vi.fn(),
  enterRecurring: vi.fn(),
}))

vi.mock('@/api/accounts', () => ({
  listAccounts: vi.fn(),
  createAccount: vi.fn(),
  updateAccount: vi.fn(),
  deleteAccount: vi.fn(),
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
  memo: 'power',
  active: true,
  label: { id: 7, name: 'utilities', color: '#2563eb', spending_visible: true },
  due_date: '2026-02-15',
  occurrence_status: 'pending',
  scheduled_amount: '85.25',
  amount_overridden: false,
  overdue_days: 5,
  last_posted: null,
  liveness: 'active',
}

function mountDialog(row: RecurringGridRow = bill) {
  return mount(EnterInLedgerDialog, {
    props: { open: true, row },
    global: { plugins: [createPinia()], stubs: { teleport: true } },
  })
}

describe('EnterInLedgerDialog', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetAllMocks()
    vi.mocked(listPayees).mockResolvedValue([{ id: 1, name: 'Acme Electric' }] as never)
    vi.mocked(listLabels).mockResolvedValue([{ id: 7, name: 'utilities' }] as never)
    vi.mocked(listRecurring).mockResolvedValue([bill] as never)
    vi.mocked(enterRecurring).mockResolvedValue({
      ...bill,
      due_date: '2026-03-15',
    } as never)
    vi.mocked(listAccounts).mockResolvedValue([
      {
        id: 1,
        name: 'Checking',
        kind: 'checking',
        institution_name: null,
        opening_balance: '0',
        current_balance: '0',
      },
      {
        id: 2,
        name: 'Savings',
        kind: 'savings',
        institution_name: null,
        opening_balance: '0',
        current_balance: '0',
      },
    ] as never)
  })

  it('prefills from the series: date and amount from the occurrence', async () => {
    const wrapper = mountDialog()
    await flushPromises()

    expect(wrapper.find('[data-test="enter-form"]').text()).toContain(
      'Enter in ledger — Acme Electric',
    )
    expect(wrapper.find('[data-test="enter-form"]').text()).toContain('Pay to')
    expect(
      (wrapper.find('[data-test="enter-date"]').element as HTMLInputElement).value,
    ).toBe('2026-02-15')
    expect(
      (wrapper.find('[data-test="enter-amount"]').element as HTMLInputElement).value,
    ).toBe('85.25')
    expect(
      (wrapper.find('[data-test="enter-memo"]').element as HTMLInputElement).value,
    ).toBe('power')
    expect(
      (wrapper.find('[data-test="label-input"]').element as HTMLInputElement).value,
    ).toBe('utilities')
  })

  it('records a manual entry with the prefilled values', async () => {
    const wrapper = mountDialog()
    await flushPromises()

    await wrapper.find('[data-test="enter-form"]').trigger('submit')
    await flushPromises()

    expect(enterRecurring).toHaveBeenCalledWith(1, {
      account_id: 1,
      date: '2026-02-15',
      amount: '85.25',
      payee_id: 1,
      memo: 'power',
      check_num: null,
      label_id: 7,
    })
    expect(wrapper.emitted('saved')).toBeTruthy()
    expect(wrapper.emitted('update:open')?.[0]).toEqual([false])
  })

  it('sends per-occurrence overrides without touching the series', async () => {
    const wrapper = mountDialog()
    await flushPromises()

    await wrapper.find('[data-test="account-input"]').setValue('2')
    await wrapper.find('[data-test="enter-date"]').setValue('2026-02-20')
    await wrapper.find('[data-test="enter-amount"]').setValue('88.10')
    await wrapper.find('[data-test="enter-check"]').setValue('0042')
    await wrapper.find('[data-test="enter-form"]').trigger('submit')
    await flushPromises()

    expect(enterRecurring).toHaveBeenCalledWith(1, {
      account_id: 2,
      date: '2026-02-20',
      amount: '88.1',
      payee_id: 1,
      memo: 'power',
      check_num: '0042',
      label_id: 7,
    })
  })

  it('sends a null label_id when the label is cleared', async () => {
    const wrapper = mountDialog()
    await flushPromises()

    await wrapper.find('[data-test="label-clear"]').trigger('click')
    await wrapper.find('[data-test="enter-form"]').trigger('submit')
    await flushPromises()

    expect(vi.mocked(enterRecurring).mock.calls[0][1]).toMatchObject({ label_id: null })
  })

  it('cancel closes without recording', async () => {
    const wrapper = mountDialog()
    await flushPromises()

    await wrapper.find('[data-test="enter-cancel"]').trigger('click')
    await flushPromises()

    expect(enterRecurring).not.toHaveBeenCalled()
    expect(wrapper.emitted('update:open')?.[0]).toEqual([false])
  })

  it('validates required fields before recording', async () => {
    const wrapper = mountDialog()
    await flushPromises()

    await wrapper.find('[data-test="enter-amount"]').setValue('')
    await wrapper.find('[data-test="enter-form"]').trigger('submit')
    await flushPromises()

    expect(enterRecurring).not.toHaveBeenCalled()
    expect(wrapper.find('[data-test="enter-error"]').text()).toContain('amount')
  })

  it('prefills a deposit with Receive from', async () => {
    const deposit: RecurringGridRow = {
      ...bill,
      id: 2,
      kind: 'deposit',
      payee: 'Example University',
      payee_id: 2,
      amount: '1500.00',
      scheduled_amount: '1500.00',
      due_date: '2026-03-01',
      next_date: '2026-03-01',
    }
    const wrapper = mountDialog(deposit)
    await flushPromises()

    expect(wrapper.find('[data-test="enter-form"]').text()).toContain('Receive from')
    expect(
      (wrapper.find('[data-test="enter-amount"]').element as HTMLInputElement).value,
    ).toBe('1500.00')
  })

  it('prefills an overridden occurrence at its own amount (#0321)', async () => {
    const wrapper = mountDialog({
      ...bill,
      scheduled_amount: '180.00',
      amount_overridden: true,
    })
    await flushPromises()
    expect(
      (wrapper.find('[data-test="enter-amount"]').element as HTMLInputElement).value,
    ).toBe('180.00')
  })
})
