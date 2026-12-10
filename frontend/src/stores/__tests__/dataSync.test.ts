import { beforeEach, describe, expect, it, vi } from 'vitest'

import {
  budgetRevision,
  domainsForCurrentRoute,
  domainsForRoute,
  handleWrite,
  ledgerRevision,
  TOOL_DOMAINS,
  type RouteDescriptor,
} from '@/stores/dataSync'

// Fake the route so `domainsForCurrentRoute` resolves deterministically without
// pulling in the full view/component graph, and stub the data stores so we can
// assert which of them `handleWrite` actually refreshes.
const mocks = vi.hoisted(() => ({
  accountsLoad: vi.fn(),
  recurringLoad: vi.fn(),
  forecastLoad: vi.fn(),
  labelsLoad: vi.fn(),
  forecastState: { loaded: true, span: { start: '2026-01-01', end: '2026-12-31' } },
  route: { path: '/settings', name: undefined as string | undefined },
}))

vi.mock('@/router', () => ({
  // Dynamic getter so reassigning `mocks.route` per-test is reflected.
  router: {
    currentRoute: {
      get value() {
        return mocks.route
      },
    },
  },
}))

vi.mock('@/stores/accounts', () => ({
  useAccountsStore: () => ({ load: mocks.accountsLoad }),
}))
vi.mock('@/stores/recurring', () => ({
  useRecurringStore: () => ({ load: mocks.recurringLoad }),
}))
vi.mock('@/stores/forecast', () => ({
  useForecastStore: () => ({
    load: mocks.forecastLoad,
    loaded: mocks.forecastState.loaded,
    span: mocks.forecastState.span,
  }),
}))
vi.mock('@/stores/labels', () => ({
  useLabelsStore: () => ({ load: mocks.labelsLoad }),
}))

const ledgerRoute: RouteDescriptor = { path: '/accounts/3', name: 'ledger' }

beforeEach(() => {
  mocks.accountsLoad.mockClear()
  mocks.recurringLoad.mockClear()
  mocks.forecastLoad.mockClear()
  mocks.labelsLoad.mockClear()
  mocks.forecastState.loaded = true
  mocks.forecastState.span = { start: '2026-01-01', end: '2026-12-31' }
  mocks.route = { path: '/settings', name: undefined }
})

describe('dataSync TOOL_DOMAINS', () => {
  it('maps ledger writes to ledger + accounts domains', () => {
    expect(TOOL_DOMAINS.update_ledger_entry).toEqual(['ledger', 'accounts'])
    expect(TOOL_DOMAINS.create_ledger_entry).toEqual(['ledger', 'accounts'])
    expect(TOOL_DOMAINS.delete_ledger_entry).toEqual(['ledger', 'accounts'])
  })

  it('maps enter_recurring to every domain it touches', () => {
    expect(TOOL_DOMAINS.enter_recurring).toEqual([
      'ledger',
      'recurring',
      'forecast',
      'accounts',
      'labels',
    ])
  })

  it('maps other recurring writes to recurring + forecast (+ labels when they can set one)', () => {
    expect(TOOL_DOMAINS.create_recurring).toEqual(['recurring', 'forecast', 'labels'])
    expect(TOOL_DOMAINS.update_recurring).toEqual(['recurring', 'forecast', 'labels'])
    expect(TOOL_DOMAINS.soft_delete_recurring).toEqual(['recurring', 'forecast'])
    expect(TOOL_DOMAINS.skip_recurring).toEqual(['recurring', 'forecast'])
    expect(TOOL_DOMAINS.set_occurrence_amounts).toEqual(['recurring', 'forecast'])
  })

  it('maps label writes to the labels domain', () => {
    expect(TOOL_DOMAINS.create_label).toEqual(['labels'])
    expect(TOOL_DOMAINS.delete_label).toEqual(['labels'])
    expect(TOOL_DOMAINS.create_labels).toEqual(['labels'])
  })

  it('maps the batch label write to every touched domain', () => {
    expect(TOOL_DOMAINS.set_labels_batch).toEqual([
      'ledger',
      'accounts',
      'recurring',
      'labels',
    ])
  })

  it('maps unknown / read tools to nothing', () => {
    expect(TOOL_DOMAINS.query_financial_data).toBeUndefined()
    expect(TOOL_DOMAINS['nonexistent_tool']).toBeUndefined()
  })
})

describe('dataSync domainsForRoute', () => {
  it('categorises each route to the domains it shows', () => {
    expect(domainsForRoute({ path: '/accounts', name: 'accounts' })).toEqual([
      'accounts',
    ])
    expect(domainsForRoute(ledgerRoute)).toEqual(['ledger', 'accounts'])
    expect(domainsForRoute({ path: '/bills', name: 'bills' })).toEqual(['recurring'])
    expect(domainsForRoute({ path: '/forecast', name: 'forecast' })).toEqual([
      'forecast',
      'recurring',
      'accounts',
    ])
    expect(domainsForRoute({ path: '/settings', name: 'settings' })).toEqual(['labels'])
  })

  it('returns no domains for routes with no matching content', () => {
    expect(domainsForRoute({ path: '/import', name: 'import' })).toEqual([])
    expect(domainsForRoute({ path: '/import-money', name: 'import-money' })).toEqual([])
  })

  it('resolves the default route through the mocked router singleton', async () => {
    mocks.route = { path: '/accounts', name: 'accounts' }
    expect(await domainsForCurrentRoute()).toEqual(['accounts'])
  })
})

describe('dataSync handleWrite', () => {
  it('refreshes accounts + bumps ledgerRevision on a ledger write on the ledger screen (AC.6)', async () => {
    const start = ledgerRevision.value
    await handleWrite('update_ledger_entry', ledgerRoute)
    expect(mocks.accountsLoad).toHaveBeenCalledTimes(1)
    expect(ledgerRevision.value).toBe(start + 1)
    expect(mocks.recurringLoad).not.toHaveBeenCalled()
    expect(mocks.forecastLoad).not.toHaveBeenCalled()
  })

  it('refreshes recurring on /bills (AC.6)', async () => {
    await handleWrite('create_recurring', { path: '/bills', name: 'bills' })
    expect(mocks.recurringLoad).toHaveBeenCalledTimes(1)
    expect(mocks.accountsLoad).not.toHaveBeenCalled()
    expect(mocks.forecastLoad).not.toHaveBeenCalled()
  })

  it('refreshes recurring and forecast on /forecast, reusing the stored span (AC.6)', async () => {
    await handleWrite('skip_recurring', { path: '/forecast', name: 'forecast' })
    expect(mocks.recurringLoad).toHaveBeenCalledTimes(1)
    expect(mocks.forecastLoad).toHaveBeenCalledWith('2026-01-01', '2026-12-31')
  })

  it('does not fetch the forecast when it was never loaded', async () => {
    mocks.forecastState.loaded = false
    await handleWrite('create_recurring', { path: '/forecast', name: 'forecast' })
    expect(mocks.recurringLoad).toHaveBeenCalledTimes(1)
    expect(mocks.forecastLoad).not.toHaveBeenCalled()
  })

  it('only refreshes the global accounts store when off-screen (AC.7)', async () => {
    const start = ledgerRevision.value
    await handleWrite('update_ledger_entry', { path: '/settings', name: 'settings' })
    // Accounts is always refreshed (sidebar balances are global); ledger/
    // recurring/forecast must NOT refresh off-screen.
    expect(mocks.accountsLoad).toHaveBeenCalledTimes(1)
    expect(ledgerRevision.value).toBe(start)
    expect(mocks.recurringLoad).not.toHaveBeenCalled()
    expect(mocks.forecastLoad).not.toHaveBeenCalled()
  })

  it('always refreshes accounts on an accounts-domain write regardless of route', async () => {
    await handleWrite('enter_recurring', { path: '/settings', name: 'settings' })
    expect(mocks.accountsLoad).toHaveBeenCalledTimes(1)
    expect(mocks.recurringLoad).not.toHaveBeenCalled()
    expect(mocks.forecastLoad).not.toHaveBeenCalled()
  })

  it('refreshes the labels store for a label write on the Settings screen', async () => {
    await handleWrite('create_label', { path: '/settings', name: 'settings' })
    expect(mocks.labelsLoad).toHaveBeenCalledTimes(1)
    await handleWrite('delete_label', { path: '/settings', name: 'settings' })
    expect(mocks.labelsLoad).toHaveBeenCalledTimes(2)
    expect(mocks.accountsLoad).not.toHaveBeenCalled()
  })

  it('does not refresh labels for a label write on a screen that shows no label content', async () => {
    await handleWrite('create_label', { path: '/accounts/3', name: 'ledger' })
    expect(mocks.labelsLoad).not.toHaveBeenCalled()
    expect(mocks.accountsLoad).not.toHaveBeenCalled()
  })

  it('uses the live router route when no explicit route is given', async () => {
    mocks.route = { path: '/accounts/3', name: 'ledger' }
    const start = ledgerRevision.value
    await handleWrite('update_ledger_entry')
    expect(mocks.accountsLoad).toHaveBeenCalled()
    expect(ledgerRevision.value).toBe(start + 1)
  })

  it('is a no-op for read and unknown tools (AC.8)', async () => {
    await handleWrite('query_financial_data', ledgerRoute)
    await handleWrite('nonexistent_tool', ledgerRoute)
    expect(mocks.accountsLoad).not.toHaveBeenCalled()
    expect(mocks.recurringLoad).not.toHaveBeenCalled()
    expect(mocks.forecastLoad).not.toHaveBeenCalled()
    expect(ledgerRevision.value).toBe(ledgerRevision.value)
  })
})

it('refreshes Budget after a write and ignores read tools', async () => {
  const before = budgetRevision.value
  await handleWrite('update_recurring', { path: '/budget', name: 'budget' })
  expect(budgetRevision.value).toBe(before + 1)
  await handleWrite('read_budget', { path: '/budget', name: 'budget' })
  expect(budgetRevision.value).toBe(before + 1)
})
