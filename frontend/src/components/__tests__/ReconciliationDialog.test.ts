import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import ReconciliationDialog from '@/components/ReconciliationDialog.vue'
import { matchReconciliation, rejectReconciliation } from '@/api/ledger'
import { listRecurring } from '@/api/recurring'

import type { LedgerEntry, RecurringGridRow } from '@/api/types'

vi.mock('@/api/ledger', () => ({
  matchReconciliation: vi.fn(),
  rejectReconciliation: vi.fn(),
}))

vi.mock('@/api/recurring', () => ({
  listRecurring: vi.fn(),
}))

function row(
  id: number,
  kind: 'bill' | 'deposit',
  payee: string,
  amount = '85.25',
): RecurringGridRow {
  return {
    budget_only: false,
    id,
    kind,
    payee,
    payee_id: id,
    account_id: 1,
    account_name: 'Checking',
    amount,
    frequency: 'monthly',
    frequency_label: 'Monthly',
    next_date: '2026-02-15',
    remaining_count: null,
    memo: null,
    active: true,
    label: null,
    due_date: '2026-02-15',
    occurrence_status: 'pending',
    scheduled_amount: amount,
    amount_overridden: false,
    overdue_days: 0,
    last_posted: null,
    liveness: 'active',
  }
}

const bill = row(11, 'bill', 'Rent Co')
const deposit = row(12, 'deposit', 'Payroll Deposit')

function entry(
  amount = '-30.00',
  reconciliation: LedgerEntry['reconciliation'] = null,
): LedgerEntry {
  return {
    id: 5,
    date: '2026-08-12',
    amount,
    payee: 'Withdrawal VENMO',
    memo: null,
    check_num: null,
    source: 'imported',
    status: 'imported',
    match_state: 'can_match',
    running_balance: '-30.00',
    reconciliation,
  }
}

const proposed = {
  link_id: 100,
  status: 'proposed',
  source: 'manual',
  occurrence_id: 9,
  due_date: '2026-08-15',
  scheduled_amount: '30.00',
  item_id: 11,
  series_payee: 'Rent Co',
  kind: 'bill',
} as const

function mountDialog(entryArg: LedgerEntry = entry('-30.00')) {
  return mount(ReconciliationDialog, {
    props: { open: true, entry: entryArg, accountId: 1 },
    global: { stubs: { teleport: true } },
  })
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('ReconciliationDialog', () => {
  it('lists every bill (by the entry sign) with its next occurrence', async () => {
    vi.mocked(listRecurring).mockResolvedValue([
      bill,
      deposit,
      { ...bill, id: 99, payee: 'Synthetic allowance', budget_only: true },
    ])
    const wrapper = mountDialog()

    await flushPromises()
    const items = wrapper.findAll('[data-test="reconcile-item"]')
    expect(items).toHaveLength(1) // Ordinary bill only; deposits and allowances cannot match.
    expect(items[0].text()).toContain('Rent Co')
    expect(items[0].text()).toContain('next 2026-02-15')
  })

  it('on match selection calls matchReconciliation and returns to the ledger', async () => {
    vi.mocked(listRecurring).mockResolvedValue([bill, deposit])
    const wrapper = mountDialog()
    await flushPromises()

    await wrapper.findAll('[data-test="reconcile-item"]')[0].trigger('click')
    await flushPromises()

    expect(matchReconciliation).toHaveBeenCalledWith(1, 5, bill.id)
    expect(wrapper.emitted('reconciled')).toBeTruthy()
    expect(wrapper.emitted('update:open')?.[0]?.[0]).toBe(false)
  })

  it('a deposit entry lists only deposits', async () => {
    vi.mocked(listRecurring).mockResolvedValue([bill, deposit])
    const wrapper = mountDialog(entry('50.00'))
    await flushPromises()

    const items = wrapper.findAll('[data-test="reconcile-item"]')
    expect(items).toHaveLength(1)
    expect(items[0].text()).toContain('Payroll Deposit')
  })

  it('"Don\'t match" rejects a proposed link and returns to the ledger', async () => {
    const withProposed = entry('-30.00', proposed)
    const wrapper = mountDialog()
    await wrapper.setProps({ entry: withProposed })
    await flushPromises()

    await wrapper.find('[data-test="recon-option-reject"]').setValue()
    await wrapper.find('[data-test="reconcile-dont-match"]').trigger('click')
    await flushPromises()

    expect(rejectReconciliation).toHaveBeenCalledWith(1, 5)
    expect(wrapper.emitted('reconciled')).toBeTruthy()
    expect(wrapper.emitted('update:open')?.[0]?.[0]).toBe(false)
  })

  it('"Don\'t match" on an unmatched row is a no-op that returns to the ledger', async () => {
    const wrapper = mountDialog()
    await flushPromises()

    await wrapper.find('[data-test="recon-option-reject"]').setValue()
    await wrapper.find('[data-test="reconcile-dont-match"]').trigger('click')
    await flushPromises()

    expect(rejectReconciliation).not.toHaveBeenCalled()
    expect(wrapper.emitted('reconciled')).toBeTruthy()
  })

  it("shows a bill's next occurrence at its overridden amount (#0321)", async () => {
    vi.mocked(listRecurring).mockResolvedValue([
      {
        ...row(13, 'bill', 'Power Co', '120.00'),
        scheduled_amount: '180.00',
        amount_overridden: true,
      },
    ])
    const wrapper = mountDialog()
    await flushPromises()
    const item = wrapper.find('[data-test="reconcile-item"]')
    expect(item.text()).toContain('$180.00')
    expect(item.text()).not.toContain('$120.00')
  })
})
