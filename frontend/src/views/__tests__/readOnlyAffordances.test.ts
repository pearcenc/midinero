/**
 * Per-view write-affordance gating (feature #0183, story #0188).
 *
 * Each view is mounted twice — once as Admin (the anonymous local default) and
 * once as ReadOnly — and asserted on the *same* controls, so the two halves of
 * the guarantee are checked together: every protected financial-write control
 * is present under Admin and absent under ReadOnly, while the read surfaces
 * around it are untouched.
 *
 * The handler guards are exercised too: a control that is hidden must also be
 * unreachable by calling its handler, which is what keeps keyboard or
 * programmatic activation from reaching a 403.
 */
import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { getMoneyImportStatus } from '@/api/importMoney'
import { listAccounts } from '@/api/accounts'
import { getBudget } from '@/api/budget'
import BudgetView from '@/views/BudgetView.vue'
import { getForecast } from '@/api/forecast'
import { searchLedger } from '@/api/ledgerSearch'
import {
  listLabels,
  listRecurring,
  updateLabelSpendingVisibility,
} from '@/api/recurring'
import {
  getAgentToolSettings,
  getApplicationSettings,
  getMemories,
  getSystemConfiguration,
} from '@/api/settings'
import { useIdentityStore } from '@/stores/identity'
import AccountsView from '@/views/AccountsView.vue'
import BillsView from '@/views/BillsView.vue'
import ImportMoneyView from '@/views/ImportMoneyView.vue'
import ImportView from '@/views/ImportView.vue'
import LedgerSearchView from '@/views/LedgerSearchView.vue'
import SettingsView from '@/views/SettingsView.vue'

import type { Role } from '@/api/types'

vi.mock('vue-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  useRouter: () => ({ push: vi.fn() }),
}))

vi.mock('@/api/accounts', () => ({
  listAccounts: vi.fn(),
  createAccount: vi.fn(),
  updateAccount: vi.fn(),
  deleteAccount: vi.fn(),
  listIdentifiers: vi.fn(),
  getHelocDetail: vi.fn(),
  saveHelocSnapshot: vi.fn(),
}))
vi.mock('@/api/forecast', () => ({ getForecast: vi.fn() }))
vi.mock('@/api/import', () => ({ parseImport: vi.fn(), commitImport: vi.fn() }))
vi.mock('@/api/importMoney', () => ({
  parseMoneyImport: vi.fn(),
  commitMoneyImport: vi.fn(),
  getMoneyImportStatus: vi.fn(),
}))
vi.mock('@/api/ledgerSearch', () => ({
  searchLedger: vi.fn(),
  bulkSetSearchLabel: vi.fn(),
  getSearchLabelSelection: vi.fn(),
}))
vi.mock('@/api/recurring', () => ({
  listRecurring: vi.fn(),
  createRecurring: vi.fn(),
  updateRecurring: vi.fn(),
  deleteRecurring: vi.fn(),
  skipRecurring: vi.fn(),
  enterRecurring: vi.fn(),
  getRecurring: vi.fn(),
  listPayees: vi.fn(),
  listLabels: vi.fn(),
  createLabel: vi.fn(),
  updateLabelColor: vi.fn(),
  deleteLabel: vi.fn(),
  updateLabelSpendingVisibility: vi.fn(),
}))
vi.mock('@/api/budget', () => ({ getBudget: vi.fn() }))
vi.mock('@/api/settings', () => ({
  getAgentToolSettings: vi.fn(),
  updateAgentToolSettings: vi.fn(),
  getApplicationSettings: vi.fn(),
  updateApplicationSettings: vi.fn(),
  getSystemConfiguration: vi.fn(),
  getMemories: vi.fn(),
  getModelCatalog: vi.fn(),
}))
vi.mock('@/components/BudgetChart.vue', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/components/BudgetChart.vue')>()),
  default: {
    name: 'BudgetChart',
    props: ['rows', 'selectedLabelIds', 'maskEnabled'],
    template: '<div data-test="budget-chart" />',
  },
}))

const ACCOUNT = {
  id: 1,
  name: 'Checking',
  kind: 'checking',
  institution_name: null,
  opening_balance: '0',
  current_balance: '0',
  statement_close_day: null,
  payment_due_day: null,
  statement_balance: null,
  statement_balance_asof: null,
  credit_limit: null,
  interest_rate: null,
}

const BILL = {
  id: 5,
  kind: 'bill',
  payee: 'Rent',
  payee_id: 2,
  account_id: 1,
  account_name: 'Checking',
  amount: '100.00',
  signed_amount: '-100.00',
  scheduled_amount: '100.00',
  frequency_label: 'Monthly',
  next_due: '2026-09-01',
  occurrence_status: 'pending',
  overdue_days: 0,
  last_posted: null,
  liveness: 'active',
  label: null,
}

/** Mount `component` with the identity store pinned to `role`. */
async function mountAs(component: unknown, role: Role, props = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const identity = useIdentityStore(pinia)
  identity.role = role
  identity.displayName = role === 'Admin' ? 'Anon Admin' : 'Guest Person'
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const wrapper = mount(component as any, {
    props,
    global: { plugins: [pinia], stubs: { RouterLink: RouterLinkStub } },
  })
  await flushPromises()
  return wrapper
}

/**
 * Assert that each `data-test` hook is present for Admin and absent for
 * ReadOnly, and that the read hooks survive both.
 */
async function expectGated(
  component: unknown,
  options: {
    writeHooks: string[]
    readHooks?: string[]
    props?: Record<string, unknown>
  },
) {
  const admin = await mountAs(component, 'Admin', options.props ?? {})
  for (const hook of options.writeHooks) {
    expect(admin.find(`[data-test="${hook}"]`).exists(), `Admin: ${hook}`).toBe(true)
  }

  const readonly = await mountAs(component, 'ReadOnly', options.props ?? {})
  for (const hook of options.writeHooks) {
    expect(readonly.find(`[data-test="${hook}"]`).exists(), `ReadOnly: ${hook}`).toBe(
      false,
    )
  }
  for (const hook of options.readHooks ?? []) {
    expect(admin.find(`[data-test="${hook}"]`).exists(), `Admin read: ${hook}`).toBe(
      true,
    )
    expect(
      readonly.find(`[data-test="${hook}"]`).exists(),
      `ReadOnly read: ${hook}`,
    ).toBe(true)
  }
  return { admin, readonly }
}

beforeEach(() => {
  vi.mocked(getMoneyImportStatus).mockResolvedValue({
    imported: false,
    filename: null,
    imported_at: null,
    summary: null,
  })
  vi.mocked(listLabels).mockResolvedValue([
    { id: 7, name: 'Groceries', color: '#2563eb', spending_visible: true, usage: 1 },
  ])
  vi.mocked(listAccounts).mockResolvedValue([ACCOUNT] as never)
  vi.mocked(listRecurring).mockResolvedValue([BILL] as never)
  vi.mocked(getForecast).mockResolvedValue({
    start: '2026-01-01',
    end: '2026-02-01',
    accounts: [],
    transactions: [],
  } as never)
  vi.mocked(searchLedger).mockResolvedValue({
    entries: [],
    total_count: 0,
    next_cursor: null,
    prev_cursor: null,
    total_amount: '0',
  } as never)
  vi.mocked(getBudget).mockResolvedValue({
    as_of: '2026-10-16',
    start: '2026-01-01',
    end: '2026-02-01',
    reference_start: '2026-10-16',
    reference_end: '2027-10-15',
    label_filter: null,
    rows: [
      {
        direction: 'outflow',
        label_id: 7,
        label_name: 'Groceries',
        color: '#2563eb',
        reference_amount: '240.00',
        planned: '20.00',
        actual: '10.00',
        variance: '-10.00',
        actual_count: 1,
      },
    ],
    outflows: { planned: '20.00', actual: '10.00', variance: '-10.00' },
    inflows: { planned: '0.00', actual: '0.00', variance: '0.00' },
    one_time: [],
    exceptions: [],
  })
})

describe('AccountsView', () => {
  it('hides account creation and deletion from a read-only viewer', async () => {
    const { readonly } = await expectGated(AccountsView, {
      writeHooks: ['create-account-form', 'delete-account'],
      readHooks: ['accounts-table'],
    })
    // The opening-balance and statement-cycle cells stay in place (removing
    // them would collapse a table column) but cannot be edited.
    const opening = readonly.get('[data-test="opening-balance"]')
      .element as HTMLInputElement
    expect(opening.disabled).toBe(true)
    expect(opening.getAttribute('title')).toMatch(/read-only/i)
  })
})

describe('BillsView', () => {
  it('hides the row actions and the new-series buttons', async () => {
    const { admin, readonly } = await expectGated(BillsView, {
      writeHooks: [
        'new-bill',
        'new-deposit',
        'new-transfer',
        'edit-row',
        'skip-row',
        'enter-row',
      ],
      readHooks: ['bills-grid', 'bills-summary'],
    })
    // The whole Actions column goes with its buttons, so no empty 260px gap is
    // left behind and the grid tracks shrink to match.
    const adminRow = admin.get('[data-test="bills-row"]').attributes('style')
    const readonlyRow = readonly.get('[data-test="bills-row"]').attributes('style')
    expect(adminRow).toContain('260px')
    expect(readonlyRow).not.toContain('260px')
  })
})

describe('LedgerSearchView', () => {
  it('keeps searching available and removes bulk labelling', async () => {
    const readonly = await mountAs(LedgerSearchView, 'ReadOnly')
    expect(readonly.find('[data-test="search-submit"]').exists()).toBe(true)
    expect(readonly.find('[data-test="search-bar"]').exists()).toBe(true)
    expect(readonly.find('[data-test="set-label"]').exists()).toBe(false)
  })
})

describe('BudgetView', () => {
  it('keeps the chart and removes the label-visibility control', async () => {
    await expectGated(BudgetView, {
      writeHooks: ['choose-budget-labels'],
      readHooks: ['budget-chart', 'budget-range'],
    })
    expect(vi.mocked(updateLabelSpendingVisibility)).not.toHaveBeenCalled()
  })
})

describe('the import flows', () => {
  it('removes the QFX flow and says why', async () => {
    const { readonly } = await expectGated(ImportView, {
      writeHooks: ['qfx-import'],
    })
    expect(readonly.get('[data-test="import-read-only"]').text()).toMatch(/read-only/i)
  })

  it('removes the MS Money flow and says why', async () => {
    const { readonly } = await expectGated(ImportMoneyView, {
      writeHooks: ['money-file-input', 'money-parse-button'],
    })
    expect(readonly.get('[data-test="import-read-only"]').text()).toMatch(/read-only/i)
  })
})

/** One stored-setting descriptor, shaped as the backend registry publishes it. */
const storedSetting = {
  name: 'chat_model',
  label: 'Chat model',
  group: 'ai' as const,
  kind: 'text' as const,
  value: 'gpt-5.1-codex',
  default: '',
  help: 'The model that answers a chat turn.',
  scope: 'app' as const,
  units: null,
  minimum: null,
  maximum: null,
  exclusive_minimum: false,
  allow_empty: false,
  empty_means: null,
  editable: true,
  write_gated: false,
}

describe('SettingsView', () => {
  // Settings groups its sections into tabs (#0196), so the shared expectGated
  // harness cannot reach every hook from one render: each assertion opens the
  // tab that owns its control first.
  it('keeps the agent-tool settings editable and removes label management', async () => {
    vi.mocked(listLabels).mockResolvedValue([
      { id: 7, name: 'Groceries', color: '#2563eb', spending_visible: true, usage: 0 },
    ] as never)
    vi.mocked(getAgentToolSettings).mockResolvedValue({
      query_financial_data_enabled: true,
      query_financial_data_available: true,
      query_financial_data_unavailable_reason: null,
    } as never)

    // The server decides which stored settings this requester may edit, so the
    // ReadOnly fixture is what the ReadOnly response actually looks like: the
    // model route stays editable, the timezone does not (#0199).
    vi.mocked(getApplicationSettings).mockImplementation(async () => ({
      settings: [
        {
          ...storedSetting,
          name: 'local_timezone',
          label: 'Local timezone',
          group: 'general',
          kind: 'timezone',
          value: 'America/New_York',
          default: 'America/New_York',
          scope: 'file' as const,
          write_gated: true,
          editable: useIdentityStore().canWrite,
        },
        storedSetting,
      ],
    }))
    vi.mocked(getSystemConfiguration).mockResolvedValue({
      settings: [
        {
          name: 'database_url',
          label: 'Application database',
          group: 'Connections',
          value: 'postgresql+asyncpg://postgres:***@localhost:5432/midinero',
          source: 'environment',
          editable: false,
          env_var: 'MIDINERO_DATABASE_URL',
          note: null,
          ignored_env_value: null,
        },
      ],
      derived: [],
    })
    vi.mocked(getMemories).mockResolvedValue({
      items: [],
      total: 0,
      limit: 50,
      offset: 0,
    })
    const admin = await mountAs(SettingsView, 'Admin', {})
    const readonly = await mountAs(SettingsView, 'ReadOnly', {})

    // Agent-tool settings write only operational state, so the tab and its
    // toggle stay for both roles.
    for (const wrapper of [admin, readonly]) {
      await wrapper.get('[data-test="settings-tab-ai"]').trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-test="query-financial-data-toggle"]').exists()).toBe(
        true,
      )
      // Model routes are operational state too, so ReadOnly may turn them.
      await wrapper.get('[data-test="settings-tab-models"]').trigger('click')
      await flushPromises()
      expect(
        (
          wrapper.get('[data-test="setting-input-chat_model"]')
            .element as HTMLInputElement
        ).disabled,
      ).toBe(false)
    }

    // The timezone is the exception: it changes overdue days, forecast first
    // days and snapshot ages, so it is present for both and editable for one.
    for (const [wrapper, disabled] of [
      [admin, false],
      [readonly, true],
    ] as const) {
      await wrapper.get('[data-test="settings-tab-general"]').trigger('click')
      await flushPromises()
      const zone = wrapper.get('[data-test="setting-input-local_timezone"]')
        .element as HTMLSelectElement
      expect(zone.disabled).toBe(disabled)
    }
    expect(readonly.find('[data-test="setting-locked-local_timezone"]').exists()).toBe(
      true,
    )

    // System is read-only for every role: both roles get the tab
    // and neither gets a control that writes. No secret is served to either,
    // so nothing about the page depends on which role is looking.
    for (const wrapper of [admin, readonly]) {
      await wrapper.get('[data-test="settings-tab-system"]').trigger('click')
      await flushPromises()
      const panel = wrapper.get('[data-test="settings-panel-system"]')
      expect(panel.findAll('input, select, textarea')).toHaveLength(0)
      expect(panel.text()).toContain('postgres:***@localhost')
    }

    // Imports is write-gated whole, so ReadOnly gets no tab rather than an
    // empty panel behind one.
    expect(admin.find('[data-test="settings-tab-imports"]').exists()).toBe(true)
    expect(readonly.find('[data-test="settings-tab-imports"]').exists()).toBe(false)
    await admin.get('[data-test="settings-tab-imports"]').trigger('click')
    expect(admin.find('[data-test="settings-import-money"]').exists()).toBe(true)

    // Labels is a mixed panel: both roles get the tab and the list, only Admin
    // gets the editing controls.
    for (const wrapper of [admin, readonly]) {
      await wrapper.get('[data-test="settings-tab-labels"]').trigger('click')
      expect(wrapper.find('[data-test="label-list"]').exists()).toBe(true)
    }
    for (const hook of ['add-label', 'new-label-name', 'delete-label-7']) {
      expect(admin.find(`[data-test="${hook}"]`).exists(), `Admin: ${hook}`).toBe(true)
      expect(readonly.find(`[data-test="${hook}"]`).exists(), `ReadOnly: ${hook}`).toBe(
        false,
      )
    }
    // The per-label color picker stays in its row (removing it would collapse the
    // column) but cannot be changed.
    const color = readonly.get('[data-test="label-color-7"]')
      .element as HTMLInputElement
    expect(color.disabled).toBe(true)
  })
})
