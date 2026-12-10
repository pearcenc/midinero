import {
  formatLocalDate,
  resolveLedgerSearchDateRange,
  type LedgerSearchDateRangePreset,
} from '@/utils/ledgerSearchDateRange'

export const BUDGET_RANGE_PRESETS = [
  { key: '30_days', label: 'Past 30 days' },
  { key: '60_days', label: 'Past 60 days' },
  { key: '90_days', label: 'Past 90 days' },
  { key: 'year_to_date', label: 'Year to date' },
  { key: '12_months', label: 'Past 12 months' },
  { key: '2_years', label: 'Past 2 years' },
  { key: 'all_time', label: 'All time' },
] as const

export type BudgetRangePreset = (typeof BUDGET_RANGE_PRESETS)[number]['key']

function addDays(date: Date, days: number): Date {
  const result = new Date(date)
  result.setDate(result.getDate() + days)
  return result
}

export function resolveBudgetDateRange(
  preset: BudgetRangePreset,
  now = new Date(),
): { dateFrom?: string; dateTo?: string } {
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  const dateTo = formatLocalDate(today)
  switch (preset) {
    case '30_days':
      return { dateFrom: formatLocalDate(addDays(today, -29)), dateTo }
    case '60_days':
      return { dateFrom: formatLocalDate(addDays(today, -59)), dateTo }
    case '90_days':
      return { dateFrom: formatLocalDate(addDays(today, -89)), dateTo }
    case 'year_to_date':
      return { dateFrom: formatLocalDate(new Date(today.getFullYear(), 0, 1)), dateTo }
    case '12_months': {
      const start = new Date(today)
      start.setFullYear(start.getFullYear() - 1)
      return { dateFrom: formatLocalDate(start), dateTo }
    }
    case '2_years': {
      const start = new Date(today)
      start.setFullYear(start.getFullYear() - 2)
      return { dateFrom: formatLocalDate(start), dateTo }
    }
    case 'all_time':
      return {}
  }
}

/** The ledger-search date filters a Budget period drills down into. */
export interface BudgetSearchDateFilters {
  dateRange: LedgerSearchDateRangePreset
  dateFrom: string
  dateTo: string
}

/**
 * Translate a Budget period into the equivalent ledger-search filters
 * (#0195), so clicking a bar lands on the same span the bar measured.
 *
 * Most periods have an exact counterpart among the search presets, and naming
 * it keeps the search page readable ("Past 30 days" rather than two dates).
 * Past 2 years has none, so it resolves to explicit custom bounds - the span
 * has to survive the trip even when the preset does not.
 */
export function budgetRangeToSearchDateFilters(
  preset: BudgetRangePreset,
  now = new Date(),
): BudgetSearchDateFilters {
  const named: Partial<Record<BudgetRangePreset, LedgerSearchDateRangePreset>> = {
    '30_days': '30_days',
    '60_days': '60_days',
    '90_days': '90_days',
    year_to_date: 'year_to_date',
    '12_months': 'one_year',
    all_time: 'all_time',
  }
  const match = named[preset]
  if (match) return { dateRange: match, dateFrom: '', dateTo: '' }
  const range = resolveBudgetDateRange(preset, now)
  return {
    dateRange: 'custom',
    dateFrom: range.dateFrom ?? '',
    dateTo: range.dateTo ?? '',
  }
}

/** The span a drill-down actually searches, for tests and callers that check. */
export function resolveBudgetSearchSpan(
  filters: BudgetSearchDateFilters,
  now = new Date(),
): { dateFrom?: string; dateTo?: string } {
  return resolveLedgerSearchDateRange(filters.dateRange, now, {
    dateFrom: filters.dateFrom,
    dateTo: filters.dateTo,
  })
}
