import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import HelocSnapshotDialog from '@/components/HelocSnapshotDialog.vue'
import { saveHelocSnapshot } from '@/api/accounts'

import type { Account, HelocSnapshot } from '@/api/types'

vi.mock('@/api/accounts', () => ({
  saveHelocSnapshot: vi.fn(),
}))

function account(overrides: Partial<Account> = {}): Account {
  return {
    id: 7,
    name: 'Home Equity Line',
    kind: 'heloc',
    institution_name: null,
    opening_balance: '-41750.00',
    current_balance: '-42500.00',
    statement_close_day: null,
    payment_due_day: null,
    statement_balance: null,
    statement_balance_asof: null,
    credit_limit: '100000.00',
    interest_rate: '7.375',
    ...overrides,
  }
}

function snapshot(overrides: Partial<HelocSnapshot> = {}): HelocSnapshot {
  return {
    id: 3,
    account_id: 7,
    as_of: '2026-07-20',
    amount_due: '412.18',
    next_due_date: '2026-09-01',
    payoff_amount: '42618.44',
    payoff_through_date: null,
    interest_ytd: '1820.37',
    interest_prior_year: '2611.09',
    late_fees: '0.00',
    source: 'lender_reported',
    ...overrides,
  }
}

function mountDialog(
  props: { snapshot?: HelocSnapshot | null; account?: Account } = {},
) {
  return mount(HelocSnapshotDialog, {
    props: {
      open: true,
      account: account(),
      snapshot: snapshot(),
      ...props,
    },
    global: { stubs: { teleport: true } },
  })
}

const field = (wrapper: ReturnType<typeof mountDialog>, testId: string) =>
  wrapper.find(`[data-test="${testId}"]`)

const value = (wrapper: ReturnType<typeof mountDialog>, testId: string) =>
  (field(wrapper, testId).element as HTMLInputElement).value

beforeEach(() => {
  vi.clearAllMocks()
  document.body.innerHTML = ''
})

describe('HelocSnapshotDialog', () => {
  it('populates from the current terms and the latest snapshot', async () => {
    const wrapper = mountDialog()
    await flushPromises()

    expect(value(wrapper, 'heloc-field-credit-limit')).toBe('100000.00')
    expect(value(wrapper, 'heloc-field-interest-rate')).toBe('7.375')
    expect(value(wrapper, 'heloc-field-amount-due')).toBe('412.18')
    expect(value(wrapper, 'heloc-field-payoff-amount')).toBe('42618.44')
    expect(value(wrapper, 'heloc-field-interest-ytd')).toBe('1820.37')
    expect(value(wrapper, 'heloc-field-late-fees')).toBe('0.00')
    // A field the lender did not report starts blank, not at zero.
    expect(value(wrapper, 'heloc-field-payoff-through-date')).toBe('')
    wrapper.unmount()
  })

  it('starts empty when no snapshot has been recorded yet', async () => {
    const wrapper = mountDialog({ snapshot: null })
    await flushPromises()
    expect(value(wrapper, 'heloc-field-amount-due')).toBe('')
    expect(value(wrapper, 'heloc-field-payoff-amount')).toBe('')
    // Terms still come from the account.
    expect(value(wrapper, 'heloc-field-credit-limit')).toBe('100000.00')
    wrapper.unmount()
  })

  it('dates the new entry today rather than reusing the old as-of date', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    const today = new Date().toISOString().slice(0, 10)
    expect(value(wrapper, 'heloc-field-as-of')).toBe(today)
    expect(value(wrapper, 'heloc-field-as-of')).not.toBe('2026-07-20')
    wrapper.unmount()
  })

  it('submits every field, sending blanks as absent and zero as zero', async () => {
    vi.mocked(saveHelocSnapshot).mockResolvedValue({} as never)
    const wrapper = mountDialog()
    await flushPromises()

    await field(wrapper, 'heloc-field-as-of').setValue('2026-08-20')
    await field(wrapper, 'heloc-field-amount-due').setValue('500.00')
    await field(wrapper, 'heloc-field-late-fees').setValue('0')
    // Clearing a field means "the lender does not report this".
    await field(wrapper, 'heloc-field-payoff-amount').setValue('')
    await field(wrapper, 'heloc-field-interest-prior-year').setValue('   ')
    await wrapper.find('[data-test="heloc-snapshot-form"]').trigger('submit')
    await flushPromises()

    expect(saveHelocSnapshot).toHaveBeenCalledWith(7, {
      as_of: '2026-08-20',
      credit_limit: '100000.00',
      interest_rate: '7.375',
      amount_due: '500.00',
      next_due_date: '2026-09-01',
      payoff_amount: null,
      payoff_through_date: null,
      interest_ytd: '1820.37',
      interest_prior_year: null,
      late_fees: '0',
    })
    wrapper.unmount()
  })

  it('emits the refreshed detail and closes on success', async () => {
    const refreshed = { snapshot_stale: false } as never
    vi.mocked(saveHelocSnapshot).mockResolvedValue(refreshed)
    const wrapper = mountDialog()
    await flushPromises()

    await wrapper.find('[data-test="heloc-snapshot-form"]').trigger('submit')
    await flushPromises()

    expect(wrapper.emitted('saved')?.[0]).toEqual([refreshed])
    expect(wrapper.emitted('update:open')?.at(-1)).toEqual([false])
    wrapper.unmount()
  })

  it('rejects a negative figure before it reaches the server', async () => {
    const wrapper = mountDialog()
    await flushPromises()

    await field(wrapper, 'heloc-field-amount-due').setValue('-25.00')
    await wrapper.find('[data-test="heloc-snapshot-form"]').trigger('submit')
    await flushPromises()

    expect(saveHelocSnapshot).not.toHaveBeenCalled()
    expect(wrapper.find('[data-test="heloc-snapshot-error"]').text()).toContain(
      'Amount due',
    )
    wrapper.unmount()
  })

  it('rejects a non-numeric figure', async () => {
    const wrapper = mountDialog()
    await flushPromises()

    await field(wrapper, 'heloc-field-payoff-amount').setValue('about 42k')
    await wrapper.find('[data-test="heloc-snapshot-form"]').trigger('submit')
    await flushPromises()

    expect(saveHelocSnapshot).not.toHaveBeenCalled()
    expect(wrapper.find('[data-test="heloc-snapshot-error"]').text()).toContain(
      'Payoff amount',
    )
    wrapper.unmount()
  })

  it('requires an as-of date', async () => {
    const wrapper = mountDialog()
    await flushPromises()

    await field(wrapper, 'heloc-field-as-of').setValue('')
    await wrapper.find('[data-test="heloc-snapshot-form"]').trigger('submit')
    await flushPromises()

    expect(saveHelocSnapshot).not.toHaveBeenCalled()
    expect(wrapper.find('[data-test="heloc-snapshot-error"]').text()).toContain(
      'as-of date',
    )
    wrapper.unmount()
  })

  it('surfaces a server rejection and stays open', async () => {
    vi.mocked(saveHelocSnapshot).mockRejectedValue(new Error('amount_due invalid'))
    const wrapper = mountDialog()
    await flushPromises()

    await wrapper.find('[data-test="heloc-snapshot-form"]').trigger('submit')
    await flushPromises()

    expect(wrapper.find('[data-test="heloc-snapshot-error"]').text()).toContain(
      'amount_due invalid',
    )
    expect(wrapper.emitted('saved')).toBeUndefined()
    expect(wrapper.emitted('update:open')).toBeUndefined()
    wrapper.unmount()
  })
})
