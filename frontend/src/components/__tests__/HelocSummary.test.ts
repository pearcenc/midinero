import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import HelocSummary from '@/components/HelocSummary.vue'
import { getHelocDetail } from '@/api/accounts'

import type { Account, HelocDetail, HelocSnapshot } from '@/api/types'

vi.mock('@/api/accounts', () => ({
  getHelocDetail: vi.fn(),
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
    as_of: '2026-08-20',
    amount_due: '412.18',
    next_due_date: '2026-09-01',
    payoff_amount: '42618.44',
    payoff_through_date: '2026-09-05',
    interest_ytd: '1820.37',
    interest_prior_year: '2611.09',
    late_fees: '0.00',
    source: 'lender_reported',
    ...overrides,
  }
}

function detail(overrides: Partial<HelocDetail> = {}): HelocDetail {
  return {
    account: account(),
    derived: {
      balance: '-42500.00',
      amount_owed: '42500.00',
      account_credit: '0.00',
      available_credit: '57500.00',
      utilization_percent: '42.500',
    },
    snapshot: snapshot(),
    snapshot_stale: false,
    stale_after_days: 45,
    ...overrides,
  }
}

async function mountSummary(value: HelocDetail) {
  vi.mocked(getHelocDetail).mockResolvedValue(value as never)
  const wrapper = mount(HelocSummary, {
    props: { account: value.account },
    global: { stubs: { teleport: true } },
  })
  await flushPromises()
  return wrapper
}

const text = (wrapper: ReturnType<typeof mount>, testId: string) =>
  wrapper.find(`[data-test="${testId}"]`).text()

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  // The expanded/collapsed choice is persisted, so clear it between tests.
  localStorage.clear()
})

describe('HelocSummary', () => {
  it('shows every figure when the account is fully populated', async () => {
    const wrapper = await mountSummary(detail())

    expect(text(wrapper, 'heloc-balance')).toBe('-$42,500.00')
    expect(text(wrapper, 'heloc-amount-owed')).toBe('$42,500.00')
    expect(text(wrapper, 'heloc-available-credit')).toBe('$57,500.00')
    expect(text(wrapper, 'heloc-credit-limit')).toBe('$100,000.00')
    expect(text(wrapper, 'heloc-utilization')).toBe('42.5%')
    expect(text(wrapper, 'heloc-rate')).toBe('7.375%')
    expect(text(wrapper, 'heloc-amount-due')).toBe('$412.18')
    expect(text(wrapper, 'heloc-next-due-date')).toBe('2026-09-01')
    expect(text(wrapper, 'heloc-payoff-amount')).toBe('$42,618.44')
    expect(text(wrapper, 'heloc-payoff-through-date')).toBe('2026-09-05')
    expect(text(wrapper, 'heloc-interest-ytd')).toBe('$1,820.37')
    expect(text(wrapper, 'heloc-interest-prior-year')).toBe('$2,611.09')
    expect(text(wrapper, 'heloc-late-fees')).toBe('$0.00')
  })

  it('renders a balance owed negatively, matching a credit card', async () => {
    const wrapper = await mountSummary(detail())
    // The signed balance is the shared value; the positive magnitude appears
    // only under the explicit "Amount owed" label.
    expect(text(wrapper, 'heloc-balance').startsWith('-')).toBe(true)
    expect(text(wrapper, 'heloc-amount-owed').startsWith('-')).toBe(false)
    expect(wrapper.find('[data-test="heloc-ledger-panel"]').text()).toContain(
      'Amount owed',
    )
  })

  it('labels each figure with the source it came from', async () => {
    const wrapper = await mountSummary(detail())
    expect(wrapper.find('[data-test="heloc-ledger-panel"]').text()).toContain(
      'From your transactions',
    )
    expect(wrapper.find('[data-test="heloc-derived-panel"]').text()).toContain(
      'Calculated',
    )
    const lender = wrapper.find('[data-test="heloc-lender-panel"]')
    expect(lender.text()).toContain('Reported by your lender')
    expect(text(wrapper, 'heloc-as-of')).toContain('2026-08-20')
  })

  it('does not claim to calculate interest, allocation, or a payoff schedule', async () => {
    const wrapper = await mountSummary(detail())
    expect(text(wrapper, 'heloc-disclaimer')).toContain('does not calculate')
  })

  it('renders a missing lender figure as unavailable, not as zero', async () => {
    const wrapper = await mountSummary(
      detail({
        snapshot: snapshot({
          payoff_amount: null,
          payoff_through_date: null,
          interest_prior_year: null,
        }),
      }),
    )
    expect(text(wrapper, 'heloc-payoff-amount')).toBe('—')
    expect(text(wrapper, 'heloc-payoff-through-date')).toBe('—')
    expect(text(wrapper, 'heloc-interest-prior-year')).toBe('—')
    // A genuine zero is still a zero.
    expect(text(wrapper, 'heloc-late-fees')).toBe('$0.00')
  })

  it('reports a zero-balance facility as zero on both sides', async () => {
    const wrapper = await mountSummary(
      detail({
        derived: {
          balance: '0.00',
          amount_owed: '0.00',
          account_credit: '0.00',
          available_credit: '100000.00',
          utilization_percent: '0.000',
        },
      }),
    )
    expect(text(wrapper, 'heloc-balance')).toBe('$0.00')
    expect(text(wrapper, 'heloc-amount-owed')).toBe('$0.00')
    expect(text(wrapper, 'heloc-utilization')).toBe('0.0%')
  })

  it('names a positive balance an account credit rather than hiding it', async () => {
    const wrapper = await mountSummary(
      detail({
        derived: {
          balance: '250.00',
          amount_owed: '0.00',
          account_credit: '250.00',
          available_credit: '100000.00',
          utilization_percent: '0.000',
        },
      }),
    )
    expect(text(wrapper, 'heloc-balance')).toBe('$250.00')
    expect(text(wrapper, 'heloc-account-credit')).toBe('$250.00')
    // The zero-floored "Amount owed" derivation does not get to stand in.
    expect(wrapper.find('[data-test="heloc-amount-owed"]').exists()).toBe(false)
  })

  it('reports an over-limit facility honestly', async () => {
    const wrapper = await mountSummary(
      detail({
        account: account({ credit_limit: '10000.00' }),
        derived: {
          balance: '-12500.00',
          amount_owed: '12500.00',
          account_credit: '0.00',
          available_credit: '-2500.00',
          utilization_percent: '125.000',
        },
      }),
    )
    expect(text(wrapper, 'heloc-available-credit')).toBe('-$2,500.00')
    expect(text(wrapper, 'heloc-utilization')).toBe('125.0%')
  })

  it('omits availability when no credit limit is recorded', async () => {
    const wrapper = await mountSummary(
      detail({
        account: account({ credit_limit: null, interest_rate: null }),
        derived: {
          balance: '-42500.00',
          amount_owed: '42500.00',
          account_credit: '0.00',
          available_credit: null,
          utilization_percent: null,
        },
      }),
    )
    expect(text(wrapper, 'heloc-available-credit')).toBe('—')
    expect(text(wrapper, 'heloc-credit-limit')).toBe('—')
    expect(text(wrapper, 'heloc-utilization')).toBe('—')
    expect(text(wrapper, 'heloc-rate')).toBe('—')
  })

  it('marks a stale snapshot without suppressing the ledger balance', async () => {
    const wrapper = await mountSummary(detail({ snapshot_stale: true }))
    expect(text(wrapper, 'heloc-stale')).toContain('45 days old')
    expect(text(wrapper, 'heloc-balance')).toBe('-$42,500.00')
    expect(text(wrapper, 'heloc-available-credit')).toBe('$57,500.00')
  })

  it('reports an absent snapshot as absent and still shows the balance', async () => {
    const wrapper = await mountSummary(detail({ snapshot: null }))
    expect(text(wrapper, 'heloc-no-snapshot')).toContain('No lender figures')
    expect(wrapper.find('[data-test="heloc-stale"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="heloc-as-of"]').exists()).toBe(false)
    expect(text(wrapper, 'heloc-balance')).toBe('-$42,500.00')
    expect(text(wrapper, 'heloc-edit-snapshot')).toContain('Add lender figures')
  })

  it('opens the snapshot editor from the account view', async () => {
    const wrapper = await mountSummary(detail())
    expect(wrapper.find('[data-test="heloc-snapshot-dialog"]').exists()).toBe(false)
    await wrapper.find('[data-test="heloc-edit-snapshot"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="heloc-snapshot-dialog"]').exists()).toBe(true)
    // The editor opens pre-filled with the figures already on record.
    expect(
      (wrapper.find('[data-test="heloc-field-amount-due"]').element as HTMLInputElement)
        .value,
    ).toBe('412.18')
  })

  it('collapses to a one-line strip carrying a figure from each source', async () => {
    const wrapper = await mountSummary(detail())
    // The panel sits above a ledger, so it opens collapsed.
    expect(wrapper.find('[data-test="heloc-details"]').isVisible()).toBe(false)
    const strip = wrapper.find('[data-test="heloc-strip"]')
    expect(strip.isVisible()).toBe(true)
    expect(text(wrapper, 'heloc-strip-balance')).toBe('-$42,500.00')
    expect(text(wrapper, 'heloc-strip-available')).toBe('$57,500.00')
    expect(text(wrapper, 'heloc-strip-utilization')).toBe('42.5%')
    expect(text(wrapper, 'heloc-strip-amount-due')).toBe('$412.18')
    expect(text(wrapper, 'heloc-strip-due-date')).toBe('2026-09-01')
    // Compact does not mean unattributed: every figure still sits under the
    // chip naming where it came from.
    expect(strip.text()).toContain('ledger')
    expect(strip.text()).toContain('derived')
    expect(strip.text()).toContain('lender')
  })

  it('reveals the full breakdown on demand and remembers the choice', async () => {
    const wrapper = await mountSummary(detail())
    await wrapper.find('[data-test="heloc-toggle-details"]').trigger('click')
    expect(wrapper.find('[data-test="heloc-details"]').isVisible()).toBe(true)
    expect(localStorage.getItem('midinero.helocDetailsExpanded')).toBe('true')

    const reopened = await mountSummary(detail())
    expect(reopened.find('[data-test="heloc-details"]').isVisible()).toBe(true)
  })

  it('flags a stale snapshot on the collapsed strip too', async () => {
    const wrapper = await mountSummary(detail({ snapshot_stale: true }))
    expect(wrapper.find('[data-test="heloc-strip-stale"]').exists()).toBe(true)
  })

  it('says so on the strip when no lender figures are on record', async () => {
    const wrapper = await mountSummary(detail({ snapshot: null }))
    expect(text(wrapper, 'heloc-strip-no-snapshot')).toContain('none recorded')
    expect(wrapper.find('[data-test="heloc-strip-amount-due"]').exists()).toBe(false)
  })

  it('surfaces a load failure instead of rendering empty figures', async () => {
    vi.mocked(getHelocDetail).mockRejectedValue(new Error('boom'))
    const wrapper = mount(HelocSummary, {
      props: { account: account() },
      global: { stubs: { teleport: true } },
    })
    await flushPromises()
    expect(text(wrapper, 'heloc-summary-error')).toContain('boom')
    expect(wrapper.find('[data-test="heloc-balance"]').exists()).toBe(false)
  })
})
