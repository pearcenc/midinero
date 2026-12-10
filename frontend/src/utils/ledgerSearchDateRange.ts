import { iso } from '@/utils/forecastSpan'

/** Date-range presets used by the ledger search filters. */

export const LEDGER_SEARCH_DATE_RANGE_PRESETS = [
  '7_days',
  '30_days',
  '60_days',
  '90_days',
  'year_to_date',
  'one_year',
  'all_time',
  'custom',
] as const

export type LedgerSearchDateRangePreset =
  (typeof LEDGER_SEARCH_DATE_RANGE_PRESETS)[number]

export interface LedgerSearchDateRange {
  dateFrom?: string
  dateTo?: string
}

/** Format a Date using the user's local calendar, without a UTC date shift. */
export const formatLocalDate = iso

function addDays(date: Date, days: number): Date {
  const result = new Date(date)
  result.setDate(result.getDate() + days)
  return result
}

/** Resolve a preset to the inclusive server-side date bounds. */
export function resolveLedgerSearchDateRange(
  preset: LedgerSearchDateRangePreset,
  now: Date = new Date(),
  custom?: Pick<LedgerSearchDateRange, 'dateFrom' | 'dateTo'>,
): LedgerSearchDateRange {
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  const todayString = formatLocalDate(today)

  switch (preset) {
    case '7_days':
      return { dateFrom: formatLocalDate(addDays(today, -6)), dateTo: todayString }
    case '30_days':
      return { dateFrom: formatLocalDate(addDays(today, -29)), dateTo: todayString }
    case '60_days':
      return { dateFrom: formatLocalDate(addDays(today, -59)), dateTo: todayString }
    case '90_days':
      return { dateFrom: formatLocalDate(addDays(today, -89)), dateTo: todayString }
    case 'year_to_date':
      return {
        dateFrom: formatLocalDate(new Date(today.getFullYear(), 0, 1)),
        dateTo: todayString,
      }
    case 'one_year': {
      const start = new Date(today)
      start.setFullYear(start.getFullYear() - 1)
      return { dateFrom: formatLocalDate(start), dateTo: todayString }
    }
    case 'custom':
      return {
        dateFrom: custom?.dateFrom || undefined,
        dateTo: custom?.dateTo || undefined,
      }
    case 'all_time':
      return {}
  }
}
