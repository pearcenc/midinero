import { defineStore } from 'pinia'
import { reactive, ref, watch } from 'vue'

import type { EntryKind, LedgerSearchEntry, LedgerSearchQuery } from '@/api/types'
import {
  LEDGER_SEARCH_DATE_RANGE_PRESETS,
  type LedgerSearchDateRangePreset,
} from '@/utils/ledgerSearchDateRange'

export const LEDGER_SEARCH_FILTERS_STORAGE_KEY = 'midinero.ledgerSearch.filters'

/**
 * The reserved ``label`` value that matches entries carrying no label. It is
 * the API's "no label" sentinel, and it is defined here because both the
 * search view's [No Label] option and the Budget drill-down send
 * it — one writable location rather than a literal repeated per caller.
 */
export const NO_LABEL_FILTER_VALUE = '__no_label__'

export interface LedgerSearchFilters {
  q: string
  accountId: number | ''
  dateRange: LedgerSearchDateRangePreset
  dateFrom: string
  dateTo: string
  amountMin: string
  amountMax: string
  kind: EntryKind | ''
  labelName: string
  labelScope: string
  budgetDirection: '' | 'outflow' | 'inflow'
}

const emptyFilters = (): LedgerSearchFilters => ({
  q: '',
  accountId: '',
  dateRange: 'year_to_date',
  dateFrom: '',
  dateTo: '',
  amountMin: '',
  amountMax: '',
  kind: '',
  labelName: '',
  labelScope: '',
  budgetDirection: '',
})

function isDateRangePreset(value: unknown): value is LedgerSearchDateRangePreset {
  return (
    typeof value === 'string' &&
    (LEDGER_SEARCH_DATE_RANGE_PRESETS as readonly string[]).includes(value)
  )
}

function loadPersistedFilters(): LedgerSearchFilters {
  const defaults = emptyFilters()
  try {
    const raw = localStorage.getItem(LEDGER_SEARCH_FILTERS_STORAGE_KEY)
    if (!raw) return defaults
    const parsed: unknown = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object') return defaults
    const value = parsed as Record<string, unknown>
    return {
      q: typeof value.q === 'string' ? value.q : defaults.q,
      accountId:
        typeof value.accountId === 'number' || value.accountId === ''
          ? value.accountId
          : defaults.accountId,
      dateRange: isDateRangePreset(value.dateRange)
        ? value.dateRange
        : defaults.dateRange,
      dateFrom: typeof value.dateFrom === 'string' ? value.dateFrom : defaults.dateFrom,
      dateTo: typeof value.dateTo === 'string' ? value.dateTo : defaults.dateTo,
      amountMin:
        typeof value.amountMin === 'string' ? value.amountMin : defaults.amountMin,
      amountMax:
        typeof value.amountMax === 'string' ? value.amountMax : defaults.amountMax,
      kind:
        value.kind === '' ||
        value.kind === 'manual' ||
        value.kind === 'withdrawal' ||
        value.kind === 'deposit' ||
        value.kind === 'transfer'
          ? value.kind
          : defaults.kind,
      labelScope: typeof value.labelScope === 'string' ? value.labelScope : '',
      budgetDirection:
        value.budgetDirection === 'outflow' || value.budgetDirection === 'inflow'
          ? value.budgetDirection
          : '',
      labelName:
        typeof value.labelName === 'string' ? value.labelName : defaults.labelName,
    }
  } catch {
    return defaults
  }
}

export const useLedgerSearchStore = defineStore('ledgerSearch', () => {
  const filters = reactive(loadPersistedFilters())
  const resultsRevision = ref(0)
  const submittedQuery = ref<LedgerSearchQuery | null>(null)
  const entries = ref<LedgerSearchEntry[]>([])
  const totalMatches = ref(0)
  const totalSum = ref('0')
  const prevCursor = ref<string | null>(null)
  const hasRun = ref(false)
  const scrollTop = ref(0)
  // Set by applyFilters; the search view consumes it once on mount. Filters
  // alone cannot say "these are new" — the store deliberately keeps the last
  // ones across navigation (#0136).
  const pendingRun = ref(false)

  watch(
    filters,
    (value) => {
      try {
        localStorage.setItem(
          LEDGER_SEARCH_FILTERS_STORAGE_KEY,
          JSON.stringify({ ...value }),
        )
      } catch {
        // Persistence is best-effort; the in-memory filters still apply.
      }
    },
    { deep: true, flush: 'sync' },
  )

  /**
   * Replace every filter with one drill-down's, and ask the search view to run
   * it on arrival (#0195).
   *
   * The reset to defaults is the point: arriving from another page means "show
   * me exactly this", and a leftover account, text, or amount filter from a
   * search run weeks ago would silently narrow the answer while looking like
   * the drill-down's own result.
   */
  function applyFilters(next: Partial<LedgerSearchFilters>): void {
    Object.assign(filters, emptyFilters(), next)
    submittedQuery.value = null
    entries.value = []
    totalMatches.value = 0
    totalSum.value = '0'
    prevCursor.value = null
    hasRun.value = false
    scrollTop.value = 0
    pendingRun.value = true
  }

  function clear(): void {
    Object.assign(filters, emptyFilters())
    submittedQuery.value = null
    entries.value = []
    totalMatches.value = 0
    totalSum.value = '0'
    prevCursor.value = null
    hasRun.value = false
    scrollTop.value = 0
    pendingRun.value = false
  }

  return {
    filters,
    submittedQuery,
    resultsRevision,
    entries,
    totalMatches,
    totalSum,
    prevCursor,
    hasRun,
    scrollTop,
    pendingRun,
    applyFilters,
    clear,
  }
})
