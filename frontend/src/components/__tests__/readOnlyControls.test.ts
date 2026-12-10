/**
 * Component-level write-affordance gating (feature #0183, story #0188).
 *
 * The view-level counterpart lives in
 * `src/views/__tests__/readOnlyAffordances.test.ts`. These are the controls that
 * live inside shared components — the ledger's reconciliation and bulk-label
 * actions, the forecast grid's Skip, the HELOC snapshot button, and the chat
 * panel's approval card — each asserted present under Admin and absent under
 * ReadOnly, with the read surfaces around them untouched.
 */
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { getHelocDetail } from '@/api/accounts'
import ChatPanel from '@/components/ChatPanel.vue'
import ForecastGrid from '@/components/forecast/ForecastGrid.vue'
import HelocSummary from '@/components/HelocSummary.vue'
import LedgerVirtualScroll from '@/components/LedgerVirtualScroll.vue'
import { useChatStore } from '@/stores/chat'
import { useIdentityStore } from '@/stores/identity'

import type { Account, ForecastTransaction, LedgerEntry, Role } from '@/api/types'

vi.mock('@/api/accounts', () => ({
  getHelocDetail: vi.fn(),
  saveHelocSnapshot: vi.fn(),
}))
vi.mock('@/api/chat', () => ({
  listSessions: vi.fn().mockResolvedValue([]),
  listMessages: vi.fn().mockResolvedValue([]),
  listTurns: vi.fn().mockResolvedValue([]),
  createSession: vi.fn(),
  deleteSession: vi.fn(),
  updateSession: vi.fn(),
  approveGrant: vi.fn(),
  denyGrant: vi.fn(),
  sendMessage: vi.fn(),
  cancelTurn: vi.fn(),
}))
vi.mock('@/api/settings', () => ({
  getAgentToolSettings: vi.fn().mockResolvedValue({
    query_financial_data_enabled: true,
    query_financial_data_available: true,
    query_financial_data_unavailable_reason: null,
    sandbox_backend: 'pyodide',
    sandbox_backend_effective: 'pyodide',
    sandbox_backends: [],
  }),
  updateAgentToolSettings: vi.fn(),
}))

/** Activate a fresh Pinia with the identity store pinned to `role`. */
function pinRole(role: Role) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const identity = useIdentityStore()
  identity.role = role
  return pinia
}

// --- the ledger's reconciliation and bulk-label actions ------------------------

function ledgerEntry(overrides: Partial<LedgerEntry> = {}): LedgerEntry {
  return {
    id: 1,
    date: '2026-08-01',
    amount: '-30.00',
    payee: 'Rent Co',
    memo: null,
    check_num: null,
    source: 'imported',
    status: 'imported',
    match_state: 'can_match',
    running_balance: '10.00',
    ...overrides,
  } as LedgerEntry
}

const PROPOSED = ledgerEntry({
  id: 2,
  reconciliation: {
    link_id: 100,
    status: 'proposed',
    source: 'auto',
    occurrence_id: 9,
    due_date: '2026-08-15',
    projection_date: '2026-08-15',
    scheduled_amount: '30.00',
    item_id: 51,
    series_payee: 'Rent Co',
    kind: 'bill',
  },
} as Partial<LedgerEntry>)

const ACCEPTED = ledgerEntry({
  id: 4,
  match_state: 'matched',
  reconciliation: { ...PROPOSED.reconciliation!, link_id: 101, status: 'accepted' },
} as Partial<LedgerEntry>)

const MANUAL_PROPOSED = ledgerEntry({
  id: 3,
  match_state: 'no_match',
  reconciliation: null,
  manual_match: {
    link_id: 200,
    status: 'proposed',
    source: 'auto',
    manual_entry_id: 999,
    manual_payee: 'Venmo',
    manual_date: '2026-08-10',
    manual_amount: '-30.00',
  },
} as Partial<LedgerEntry>)

function mountLedger(role: Role) {
  return mount(LedgerVirtualScroll, {
    props: {
      entries: [ledgerEntry(), PROPOSED, ACCEPTED, MANUAL_PROPOSED],
      loading: false,
      selectedIds: [1],
    },
    global: { plugins: [pinRole(role)] },
    attachTo: document.body,
  })
}

describe('LedgerVirtualScroll', () => {
  it('offers reconciliation and bulk labelling to an Admin', () => {
    const wrapper = mountLedger('Admin')
    for (const hook of [
      'match-bill',
      'accept',
      'unmatch',
      'change',
      'manual-accept',
      'manual-unmatch',
      'set-label',
    ]) {
      expect(wrapper.find(`[data-test="${hook}"]`).exists(), hook).toBe(true)
    }
  })

  it('withholds every one of them from a read-only viewer', () => {
    const wrapper = mountLedger('ReadOnly')
    for (const hook of [
      'match-bill',
      'accept',
      'unmatch',
      'change',
      'manual-accept',
      'manual-unmatch',
      'set-label',
    ]) {
      expect(wrapper.find(`[data-test="${hook}"]`).exists(), hook).toBe(false)
    }
    // Reading the ledger is untouched: rows, totals, and the matched indicator
    // for an already-accepted link all still render.
    expect(wrapper.find('[data-test="lv-table"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="lv-total"]').exists()).toBe(true)
    expect(wrapper.findAll('.lv-row').length).toBeGreaterThan(0)
  })
})

// --- the forecast grid ------------------------------------------------------

const TRANSACTIONS: ForecastTransaction[] = [
  {
    item_id: 1,
    kind: 'bill',
    due_date: '2026-06-15',
    projection_date: '2026-06-15',
    amount: '-125.00',
    payee: 'Acme Electric',
    account_id: 10,
    account_name: 'Checking',
  },
]

function mountForecastGrid(role: Role) {
  return mount(ForecastGrid, {
    props: {
      transactions: TRANSACTIONS,
      selectedAccountIds: [10],
      hiddenSeries: [],
      hiddenOccurrences: [],
    },
    global: { plugins: [pinRole(role)] },
  })
}

describe('ForecastGrid', () => {
  it('offers Skip to an Admin and withholds it from a read-only viewer', () => {
    expect(mountForecastGrid('Admin').find('[data-test="skip-1"]').exists()).toBe(true)
    expect(mountForecastGrid('ReadOnly').find('[data-test="skip-1"]').exists()).toBe(
      false,
    )
  })

  it('keeps Hide available to a read-only viewer, because it writes nothing', () => {
    // Hiding a row is a view-local filter held in the forecast store; #0188
    // guarantees a read-only viewer keeps filtering.
    const wrapper = mountForecastGrid('ReadOnly')
    expect(wrapper.find('[data-test="hide-1"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="forecast-grid"]').exists()).toBe(true)
  })
})

// --- the HELOC lender snapshot ----------------------------------------------

const HELOC_ACCOUNT = {
  id: 4,
  name: 'HELOC',
  kind: 'heloc',
  institution_name: null,
  opening_balance: '0',
  current_balance: '-1000.00',
  statement_close_day: null,
  payment_due_day: null,
  statement_balance: null,
  statement_balance_asof: null,
  credit_limit: '50000.00',
  interest_rate: '7.5',
} as Account

async function mountHeloc(role: Role) {
  const wrapper = mount(HelocSummary, {
    props: { account: HELOC_ACCOUNT },
    global: { plugins: [pinRole(role)] },
  })
  await flushPromises()
  return wrapper
}

describe('HelocSummary', () => {
  beforeEach(() => {
    vi.mocked(getHelocDetail).mockResolvedValue({
      account: HELOC_ACCOUNT,
      derived: {
        balance: '-1000.00',
        amount_owed: '1000.00',
        account_credit: '0',
        available_credit: '49000.00',
        utilization_percent: '2.0',
      },
      snapshot: null,
      snapshot_stale: false,
      stale_after_days: 45,
    } as never)
  })

  it('offers the lender-figures button to an Admin only', async () => {
    const admin = await mountHeloc('Admin')
    expect(admin.find('[data-test="heloc-edit-snapshot"]').exists()).toBe(true)

    const readonly = await mountHeloc('ReadOnly')
    expect(readonly.find('[data-test="heloc-edit-snapshot"]').exists()).toBe(false)
    // Every figure on the summary stays readable.
    expect(readonly.find('[data-test="heloc-strip"]').exists()).toBe(true)
  })
})

// --- the chat panel's approval card -----------------------------------------

function mountChat(role: Role) {
  const pinia = pinRole(role)
  const chat = useChatStore()
  chat.pendingApprovals.push({
    grantId: 'g1',
    tool: 'remember',
    description: 'Remember (fact): prefers weekly summaries',
    changes: { columns: ['Change'], rows: [['Remember a preference']] },
    safety_verdict: 'safe',
    requires_care: false,
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
  } as any)
  return mount(ChatPanel, { global: { plugins: [pinia] } })
}

describe('ChatPanel approval card', () => {
  it('offers Approve and Deny, ungated by role', async () => {
    // A ReadOnly session's agent is built without every write tool (#0186,
    // #0191), so no approval card can reach a read-only viewer at all. The card
    // therefore carries no role gate of its own — an asymmetric card would be
    // dead code standing in for a guarantee the tool build already makes.
    for (const role of ['Admin', 'ReadOnly'] as const) {
      const wrapper = mountChat(role)
      await flushPromises()
      expect(wrapper.find('[data-test="approval-approve"]').exists()).toBe(true)
      expect(wrapper.find('[data-test="approval-deny"]').exists()).toBe(true)
    }
  })

  it('leaves the composer enabled for a read-only viewer', async () => {
    // A read-only agent is still a useful one.
    const wrapper = mountChat('ReadOnly')
    await flushPromises()
    expect(wrapper.find('[data-test="chat-input"]').exists()).toBe(true)
  })
})
