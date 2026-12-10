import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import RecurringFormDialog from '@/components/RecurringFormDialog.vue'
import {
  createRecurring,
  getOverrideImpact,
  listFrequencies,
  listLabels,
  listPayees,
  listRecurring,
  updateRecurring,
} from '@/api/recurring'
import { listAccounts } from '@/api/accounts'

import type { FrequencyOption, RecurringGridRow } from '@/api/types'

vi.mock('@/api/recurring', () => ({
  listPayees: vi.fn(),
  createPayee: vi.fn(),
  listLabels: vi.fn(),
  createLabel: vi.fn(),
  listFrequencies: vi.fn(),
  listRecurring: vi.fn(),
  createRecurring: vi.fn(),
  updateRecurring: vi.fn(),
  getOverrideImpact: vi.fn(),
}))

vi.mock('@/api/accounts', () => ({
  listAccounts: vi.fn(),
  createAccount: vi.fn(),
  updateAccount: vi.fn(),
  deleteAccount: vi.fn(),
}))

const frequencies = [
  { key: 'once', label: 'Only once', months: 0, days: 0 },
  { key: 'daily', label: 'Daily', months: 0, days: 1 },
  { key: 'weekly', label: 'Weekly', months: 0, days: 7 },
  { key: 'biweekly', label: 'Every other week', months: 0, days: 14 },
  { key: 'semimonthly', label: 'Twice a month', months: 0, days: 15 },
  { key: 'monthly', label: 'Monthly', months: 1, days: 0 },
  { key: 'bimonthly', label: 'Every other month', months: 0, days: 61 },
  { key: 'quarterly', label: 'Every three months', months: 3, days: 0 },
  { key: 'every4months', label: 'Every 4 months', months: 4, days: 0 },
  { key: 'semiannual', label: 'Twice a year', months: 6, days: 0 },
  { key: 'every6months', label: 'Every 6 months', months: 6, days: 0 },
  { key: 'yearly', label: 'Yearly', months: 12, days: 0 },
]

function mountDialog(
  overrides: {
    kind?: 'bill' | 'deposit' | 'transfer'
    existing?: RecurringGridRow | null
  } = {},
) {
  return mount(RecurringFormDialog, {
    props: {
      open: true,
      kind: overrides.kind ?? 'bill',
      existing: overrides.existing ?? null,
    },
    global: {
      plugins: [createPinia()],
      stubs: { teleport: true },
    },
  })
}

describe('RecurringFormDialog', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetAllMocks()
    vi.mocked(listFrequencies).mockResolvedValue(frequencies as never)
    vi.mocked(listPayees).mockResolvedValue([{ id: 1, name: 'Acme Electric' }] as never)
    vi.mocked(listLabels).mockResolvedValue([] as never)
    vi.mocked(listRecurring).mockResolvedValue([] as never)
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
        name: 'Card',
        kind: 'credit',
        institution_name: null,
        opening_balance: '0',
        current_balance: '-10',
      },
    ] as never)
  })

  it('preserves edits made before frequencies arrive', async () => {
    let resolveFrequencies!: (options: FrequencyOption[]) => void
    vi.mocked(listFrequencies).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveFrequencies = resolve
      }),
    )
    const wrapper = mountDialog()
    const amount = wrapper.get<HTMLInputElement>('[data-test="amount-input"]')
    expect(wrapper.get<HTMLButtonElement>('[data-test="save"]').element.disabled).toBe(
      true,
    )
    await amount.setValue('85.25')

    resolveFrequencies(frequencies)
    await flushPromises()

    expect(amount.element.value).toBe('85.25')
    expect(wrapper.findAll('[data-test="frequency-select"] option')).toHaveLength(
      frequencies.length + 1,
    )
    expect(wrapper.get<HTMLButtonElement>('[data-test="save"]').element.disabled).toBe(
      false,
    )
  })

  it('creates a bill with the assembled payload', async () => {
    vi.mocked(createRecurring).mockResolvedValue({ id: 9 } as never)
    const wrapper = mountDialog({ kind: 'bill' })
    await flushPromises()

    // Pay by autocomplete.
    await wrapper.find('[data-test="payee-input"]').setValue('Acme Electric')
    await wrapper.find('[data-test="payee-input"]').trigger('focus')
    await wrapper.find('[data-test="payee-option"]').trigger('mousedown')

    // The account dropdown is bank-only.
    const accountOptions = wrapper
      .findAll('[data-test="account-input"] option')
      .map((o) => (o.element as HTMLOptionElement).value)
    expect(accountOptions).toContain('1')
    expect(accountOptions).not.toContain('2')
    await wrapper.find('[data-test="account-input"]').setValue('1')

    await wrapper.find('[data-test="amount-input"]').setValue('85.25')
    await wrapper.find('[data-test="next-date-input"]').setValue('2026-02-15')

    await wrapper.find('[data-test="recurring-form"]').trigger('submit')
    await flushPromises()

    expect(createRecurring).toHaveBeenCalledWith({
      kind: 'bill',
      budget_only: false,
      to_account_id: null,
      payee_id: 1,
      account_id: 1,
      amount: '85.25',
      frequency: 'monthly',
      next_date: '2026-02-15',
      remaining_count: null,
      memo: null,
      label_id: null,
    })
  })

  it('creates a deposit with flipped labels and a finite series', async () => {
    vi.mocked(createRecurring).mockResolvedValue({ id: 10 } as never)
    const wrapper = mountDialog({ kind: 'deposit' })
    await flushPromises()

    expect(wrapper.find('[data-test="recurring-form"]').text()).toContain('New deposit')
    expect(wrapper.find('[data-test="recurring-form"]').text()).toContain(
      'Receive from',
    )

    await wrapper.find('[data-test="payee-input"]').setValue('Acme Electric')
    await wrapper.find('[data-test="payee-input"]').trigger('focus')
    await wrapper.find('[data-test="payee-option"]').trigger('mousedown')
    await wrapper.find('[data-test="account-input"]').setValue('1')
    await wrapper.find('[data-test="amount-input"]').setValue('900.00')
    await wrapper.find('[data-test="next-date-input"]').setValue('2026-03-01')

    await wrapper.find('[data-test="ends-checkbox"]').setValue(true)
    await wrapper.find('[data-test="remaining-input"]').setValue('4')

    await wrapper.find('[data-test="recurring-form"]').trigger('submit')
    await flushPromises()

    expect(createRecurring).toHaveBeenCalledWith(
      expect.objectContaining({
        kind: 'deposit',
        remaining_count: 4,
      }),
    )
  })

  it('prefills on edit and saves via PATCH', async () => {
    const existing = {
      id: 5,
      kind: 'deposit',
      payee: 'Example University',
      payee_id: 2,
      account_id: 1,
      account_name: 'Checking',
      amount: '900.00',
      frequency: 'monthly',
      frequency_label: 'Monthly',
      next_date: '2026-03-01',
      remaining_count: 12,
      memo: 'stipend',
      active: true,
      label: { id: 7, name: 'income', color: '#059669', spending_visible: true },
      due_date: '2026-03-01',
      occurrence_status: 'pending',
      scheduled_amount: '900.00',
      amount_overridden: false,
      overdue_days: 0,
      liveness: 'active',
    } as RecurringGridRow
    vi.mocked(updateRecurring).mockResolvedValue(existing as never)
    const wrapper = mountDialog({ kind: 'deposit', existing })
    await flushPromises()

    expect(wrapper.find('[data-test="recurring-form"]').text()).toContain(
      'Edit deposit',
    )
    expect(
      (wrapper.find('[data-test="payee-input"]').element as HTMLInputElement).value,
    ).toBe('Example University')

    await wrapper.find('[data-test="recurring-form"]').trigger('submit')
    await flushPromises()

    expect(updateRecurring).toHaveBeenCalledWith(
      5,
      expect.objectContaining({
        kind: 'deposit',
        payee_id: 2,
        account_id: 1,
        amount: '900.00',
        next_date: '2026-03-01',
        remaining_count: 12,
        memo: 'stipend',
        label_id: 7,
      }),
    )
  })

  it('shows the end-date hint for a finite series', async () => {
    const wrapper = mountDialog({ kind: 'bill' })
    await flushPromises()

    await wrapper.find('[data-test="next-date-input"]').setValue('2026-01-31')
    await wrapper.find('[data-test="ends-checkbox"]').setValue(true)
    await wrapper.find('[data-test="remaining-input"]').setValue('3')
    await flushPromises()

    // Jan 31 + 2 monthly steps -> Mar 31 (month-end safe).
    expect(wrapper.find('[data-test="end-hint"]').text()).toContain('2026-03-31')
  })

  it('validates required fields before submitting', async () => {
    const wrapper = mountDialog({ kind: 'bill' })
    await flushPromises()

    await wrapper.find('[data-test="recurring-form"]').trigger('submit')
    await flushPromises()

    expect(createRecurring).not.toHaveBeenCalled()
    expect(wrapper.find('[data-test="recurring-error"]').text()).toContain('payee')
  })

  describe('occurrence override discard warning (#0320)', () => {
    const existing = {
      id: 5,
      kind: 'bill',
      payee: 'Acme Electric',
      payee_id: 1,
      account_id: 1,
      account_name: 'Checking',
      amount: '120.00',
      frequency: 'monthly',
      frequency_label: 'Monthly',
      next_date: '2026-03-01',
      remaining_count: null,
      memo: null,
      active: true,
      label: null,
      due_date: '2026-03-01',
      occurrence_status: 'pending',
      scheduled_amount: '120.00',
      amount_overridden: false,
      overdue_days: 0,
      last_posted: null,
      liveness: 'active',
    } as RecurringGridRow

    it('asks nothing and warns nothing while the schedule is unchanged', async () => {
      const wrapper = mountDialog({ existing })
      await flushPromises()
      await wrapper.find('[data-test="amount-input"]').setValue('130')
      await flushPromises()
      expect(getOverrideImpact).not.toHaveBeenCalled()
      expect(wrapper.find('[data-test="override-discard-warning"]').exists()).toBe(
        false,
      )
    })

    it('says how many overrides a frequency change would discard', async () => {
      vi.mocked(getOverrideImpact).mockResolvedValue({
        discarded_count: 2,
        discarded_dates: ['2026-04-01', '2026-05-01'],
      })
      const wrapper = mountDialog({ existing })
      await flushPromises()
      await wrapper.find('[data-test="frequency-select"]').setValue('weekly')
      await flushPromises()

      expect(getOverrideImpact).toHaveBeenCalledWith(5, {
        id: 5,
        next_date: '2026-03-01',
        frequency: 'weekly',
        remaining_count: null,
      })
      expect(wrapper.find('[data-test="override-discard-warning"]').text()).toContain(
        '2 occurrence overrides will be discarded',
      )

      // Back to the saved schedule: nothing would be discarded.
      await wrapper.find('[data-test="frequency-select"]').setValue('monthly')
      await flushPromises()
      expect(wrapper.find('[data-test="override-discard-warning"]').exists()).toBe(
        false,
      )
    })

    it('checks a next-date change and stays quiet when nothing is stranded', async () => {
      vi.mocked(getOverrideImpact).mockResolvedValue({
        discarded_count: 0,
        discarded_dates: [],
      })
      const wrapper = mountDialog({ existing })
      await flushPromises()
      await wrapper.find('[data-test="next-date-input"]').setValue('2026-04-01')
      await flushPromises()
      expect(getOverrideImpact).toHaveBeenCalledTimes(1)
      expect(wrapper.find('[data-test="override-discard-warning"]').exists()).toBe(
        false,
      )
    })
  })
})

describe('Single label on a recurring series', () => {
  it('replaces and clears its single classification', async () => {
    setActivePinia(createPinia())
    vi.mocked(listFrequencies).mockResolvedValue(frequencies as never)
    vi.mocked(listPayees).mockResolvedValue([
      { id: 1, name: 'Synthetic utility' },
    ] as never)
    vi.mocked(listLabels).mockResolvedValue([
      { id: 7, name: 'Ordinary', color: '#112233', spending_visible: true, usage: 1 },
      {
        id: 8,
        name: 'Budget only',
        color: '#445566',
        spending_visible: true,
        usage: 0,
      },
    ])
    const existing = {
      id: 40,
      kind: 'bill',
      payee: 'Synthetic utility',
      payee_id: 1,
      account_id: 1,
      amount: '25.00',
      frequency: 'monthly',
      next_date: '2026-10-20',
      remaining_count: null,
      memo: null,
      label_id: 7,
      label: { id: 7, name: 'Ordinary', color: '#112233', spending_visible: true },
    } as RecurringGridRow
    const wrapper = mountDialog({ existing })
    await flushPromises()
    const selector = wrapper.findComponent({ name: 'LabelSelect' })
    expect(selector.props('modelValue').id).toBe(7)
    selector.vm.$emit('update:modelValue', {
      id: 8,
      name: 'Budget only',
      color: '#445566',
      spending_visible: true,
    })
    await flushPromises()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(vi.mocked(updateRecurring).mock.calls.at(-1)?.[1]).toMatchObject({
      label_id: 8,
    })
    await wrapper.get('[data-test="label-clear"]').trigger('click')
    await flushPromises()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(vi.mocked(updateRecurring).mock.calls.at(-1)?.[1]).toMatchObject({
      label_id: null,
    })
    wrapper.unmount()
  })
  it('explains Budget Only for bills and hides the option for deposits', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    expect(wrapper.get('[data-test="budget-only-hint"]').text()).toContain(
      'no single transaction pays',
    )
    await wrapper.get('[data-test="budget-only-checkbox"]').setValue(true)
    expect(
      (wrapper.get('[data-test="budget-only-checkbox"]').element as HTMLInputElement)
        .checked,
    ).toBe(true)
    wrapper.unmount()
    const deposit = mountDialog({ kind: 'deposit' })
    await flushPromises()
    expect(deposit.find('[data-test="budget-only-checkbox"]').exists()).toBe(false)
    deposit.unmount()
  })
  it.each([false, true])(
    'persists a Budget Only transition from %s and warns about dismissal',
    async (wasBudgetOnly) => {
      const existing: RecurringGridRow = {
        id: 51,
        budget_only: wasBudgetOnly,
        kind: 'bill',
        payee: 'Synthetic allowance',
        payee_id: 1,
        account_id: 1,
        account_name: 'Checking',
        amount: '100.00',
        frequency: 'monthly',
        frequency_label: 'Monthly',
        next_date: '2026-10-01',
        remaining_count: null,
        memo: null,
        active: true,
        label: null,
        due_date: '2026-10-01',
        occurrence_status: 'pending',
        scheduled_amount: '100.00',
        amount_overridden: false,
        overdue_days: wasBudgetOnly ? 0 : 5,
        last_posted: null,
        liveness: 'active',
      }
      vi.mocked(updateRecurring).mockResolvedValue(existing)
      const wrapper = mountDialog({ existing })
      await flushPromises()
      expect(
        (wrapper.get('[data-test="budget-only-checkbox"]').element as HTMLInputElement)
          .checked,
      ).toBe(wasBudgetOnly)
      await wrapper.get('[data-test="budget-only-checkbox"]').setValue(!wasBudgetOnly)
      expect(wrapper.find('[data-test="budget-only-warning"]').exists()).toBe(
        !wasBudgetOnly,
      )
      await wrapper.get('form').trigger('submit')
      await flushPromises()
      expect(updateRecurring).toHaveBeenCalledWith(
        51,
        expect.objectContaining({ budget_only: !wasBudgetOnly, label_id: null }),
      )
      wrapper.unmount()
    },
  )
  it('creates a transfer from accounts without asking for a payee', async () => {
    vi.mocked(listAccounts).mockResolvedValue([
      { id: 1, name: 'Checking', kind: 'checking' },
      { id: 3, name: 'Savings', kind: 'savings' },
    ] as never)
    vi.mocked(createRecurring).mockResolvedValue({ id: 9 } as never)
    const wrapper = mountDialog({ kind: 'transfer' })
    await flushPromises()
    expect(wrapper.get('h2').text()).toBe('New transfer')
    expect(wrapper.find('[data-test="payee-input"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="transfer-checkbox"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="budget-only-checkbox"]').exists()).toBe(false)
    await wrapper.findAll('[data-test="account-input"]')[0].setValue('1')
    await wrapper.get('[data-test="amount-input"]').setValue('234')
    await wrapper.get('[data-test="next-date-input"]').setValue('2026-03-15')
    await wrapper.get('form').trigger('submit')
    expect(createRecurring).not.toHaveBeenCalled()
    await wrapper.get('[data-test="transfer-destination"] select').setValue('3')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(createRecurring).toHaveBeenCalledWith(
      expect.objectContaining({
        to_account_id: 3,
        account_id: 1,
        budget_only: false,
        kind: 'bill',
      }),
    )
    expect(vi.mocked(createRecurring).mock.calls[0][0]).not.toHaveProperty('payee_id')
  })
})
