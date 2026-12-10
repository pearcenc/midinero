import { describe, expect, it } from 'vitest'

import {
  resolveBudgetDateRange,
  resolveBudgetSearchSpan,
  BUDGET_RANGE_PRESETS,
  budgetRangeToSearchDateFilters,
} from '@/utils/budgetDateRange'

const now = new Date(2026, 7, 27, 15, 30)

describe('budgetRangeToSearchDateFilters', () => {
  it('names the search preset whenever one measures the same span', () => {
    expect(budgetRangeToSearchDateFilters('30_days', now)).toEqual({
      dateRange: '30_days',
      dateFrom: '',
      dateTo: '',
    })
    expect(budgetRangeToSearchDateFilters('12_months', now).dateRange).toBe('one_year')
    expect(budgetRangeToSearchDateFilters('all_time', now).dateRange).toBe('all_time')
  })

  it('falls back to explicit bounds for a period search has no preset for', () => {
    expect(budgetRangeToSearchDateFilters('2_years', now)).toEqual({
      dateRange: 'custom',
      dateFrom: '2024-08-27',
      dateTo: '2026-08-27',
    })
  })

  it('lands on exactly the span the chart measured, for every period', () => {
    for (const { key } of BUDGET_RANGE_PRESETS) {
      expect(
        resolveBudgetSearchSpan(budgetRangeToSearchDateFilters(key, now), now),
      ).toEqual(resolveBudgetDateRange(key, now))
    }
  })
})
