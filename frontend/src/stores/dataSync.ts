import { ref } from 'vue'
import { defineStore } from 'pinia'
import type { RouteRecordName } from 'vue-router'

import { useAccountsStore } from '@/stores/accounts'
import { useForecastStore } from '@/stores/forecast'
import { useRecurringStore } from '@/stores/recurring'
import { useLabelsStore } from '@/stores/labels'

/**
 * Post-write data refresh coordinator (feature #0054).
 *
 * The AI chat can execute write tools (ledger / recurring / label mutations) that
 * change data the rest of the app shows. This store maps each write tool to
 * the data domains it touches, maps the current route to the domains that
 * screen categorically shows, and triggers an async refresh of the matching
 * Pinia stores (or bumps a `ledgerRevision` counter for page-local ledger
 * state) so the user sees the resulting changed data without acting. It is
 * frontend-only — the SSE stream already surfaces completed writes via
 * `tool_result { kind: 'write', ok: true }`, which the chat store feeds into
 * `handleWrite()`.
 *
 * Read tools never touch data, so they never trigger a refresh.
 */
export type DataDomain =
  'accounts' | 'ledger' | 'recurring' | 'forecast' | 'labels' | 'budget'

/**
 * Which data domains each write tool mutates. Keyed by the exact backend tool
 * names from `backend/app/agent_tools.py` `DATA_TOOL_ALLOWLIST`. Unknown /
 * read tools map to `[]` and are no-ops.
 */
export const TOOL_DOMAINS: Record<string, DataDomain[]> = {
  create_ledger_entry: ['ledger', 'accounts'],
  update_ledger_entry: ['ledger', 'accounts'],
  delete_ledger_entry: ['ledger', 'accounts'],
  enter_recurring: ['ledger', 'recurring', 'forecast', 'accounts', 'labels'],
  create_recurring: ['recurring', 'forecast', 'labels'],
  update_recurring: ['recurring', 'forecast', 'labels'],
  soft_delete_recurring: ['recurring', 'forecast'],
  skip_recurring: ['recurring', 'forecast'],
  set_occurrence_amounts: ['recurring', 'forecast'],
  create_label: ['labels'],
  delete_label: ['labels'],
  create_labels: ['labels'],
  set_labels_batch: ['ledger', 'accounts', 'recurring', 'labels'],
}

/**
 * A minimal route descriptor shaped like a Vue Router `RouteLocationNormalized`
 * (enough fields for `domainsForRoute`). Kept as a plain interface so the pure
 * function is unit-testable without touching the live router singleton.
 */
export interface RouteDescriptor {
  path: string
  name?: RouteRecordName | null
}

/**
 * The data domains a route categorically shows. A screen that renders a data
 * domain gets refreshed when a write touches that domain; routes with no
 * matching content return `[]`. Pure and side-effect free.
 */
export function domainsForRoute(route: RouteDescriptor): DataDomain[] {
  const name = route.name ?? null
  if (route.path === '/accounts' || name === 'accounts') return ['accounts']
  if (route.path.startsWith('/accounts/') || name === 'ledger') {
    return ['ledger', 'accounts']
  }
  if (route.path === '/bills' || name === 'bills') return ['recurring']
  if (route.path === '/forecast' || name === 'forecast') {
    return ['forecast', 'recurring', 'accounts']
  }
  if (route.path === '/budget' || name === 'budget') return ['budget', 'labels']
  if (route.path === '/settings' || name === 'settings') return ['labels']
  return []
}

/**
 * Domains currently shown, derived from the live router's current route.
 *
 * The router module is imported lazily (dynamic import) so that importing this
 * store does not eagerly load the whole view/router graph — which would couple
 * every chat-consuming component to the real router and break unit tests that
 * mock `vue-router`. At call time the app's router is already installed.
 */
export async function domainsForCurrentRoute(): Promise<DataDomain[]> {
  const { router } = await import('@/router')
  const { path, name } = router.currentRoute.value
  return domainsForRoute({ path, name })
}

/**
 * Reactive counter for ledger-page-local state. Bumped when a write touches
 * ledger data while the ledger screen is showing; `LedgerView` watches it and
 * re-runs its `loadTail()` page refetch.
 */
export const ledgerRevision = ref(0)
export const budgetRevision = ref(0)

/**
 * Refresh the stores whose domains a completed write tool touched.
 *
 * `route` is optional and only used by tests to inject a fake route; in the
 * app it derives from the live router (lazily imported). Async because it may
 * (lazily) load the router to resolve the current route. Callers treat it as
 * fire-and-forget (`void`); every store call is `void`-ignored and the function
 * never throws to the caller.
 *
 * The `accounts` store is always refreshed on any accounts-domain write,
 * regardless of route — the left sidebar renders balances on every screen, so
 * it must stay live globally (documented decision).
 */
export async function handleWrite(
  tool: string,
  route?: RouteDescriptor,
): Promise<void> {
  const changed = TOOL_DOMAINS[tool] ?? []
  if (changed.length === 0) return
  const shown =
    route !== undefined ? domainsForRoute(route) : await domainsForCurrentRoute()

  if (changed.includes('accounts')) {
    void useAccountsStore().load()
  }
  if (changed.includes('recurring') && shown.includes('recurring')) {
    void useRecurringStore().load()
  }
  if (changed.includes('forecast') && shown.includes('forecast')) {
    const forecast = useForecastStore()
    const span = forecast.span
    // Only refresh a forecast that has actually been loaded; reuse its span.
    if (forecast.loaded && span) {
      void forecast.load(span.start, span.end)
    }
  }
  if (changed.includes('labels') && shown.includes('labels')) {
    void useLabelsStore().load()
  }
  if (shown.includes('budget')) budgetRevision.value += 1
  if (changed.includes('ledger') && shown.includes('ledger')) {
    ledgerRevision.value += 1
  }
}

export const useDataSyncStore = defineStore('dataSync', () => {
  return {
    ledgerRevision,
    budgetRevision,
    TOOL_DOMAINS,
    domainsForRoute,
    domainsForCurrentRoute,
    handleWrite,
  }
})
