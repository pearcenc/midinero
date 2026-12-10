import { describe, expect, it } from 'vitest'

import {
  formatLocalDate,
  resolveLedgerSearchDateRange,
} from '@/utils/ledgerSearchDateRange'

const now = new Date(2026, 7, 27, 15, 30)

describe('ledger search date ranges', () => {
  it('resolves rolling day presets inclusively through today', () => {
    expect(resolveLedgerSearchDateRange('7_days', now)).toEqual({
      dateFrom: '2026-08-21',
      dateTo: '2026-08-27',
    })
    expect(resolveLedgerSearchDateRange('30_days', now)).toEqual({
      dateFrom: '2026-07-29',
      dateTo: '2026-08-27',
    })
    expect(resolveLedgerSearchDateRange('60_days', now)).toEqual({
      dateFrom: '2026-06-29',
      dateTo: '2026-08-27',
    })
    expect(resolveLedgerSearchDateRange('90_days', now)).toEqual({
      dateFrom: '2026-05-30',
      dateTo: '2026-08-27',
    })
  })

  it('resolves year to date, one year, all time, and custom ranges', () => {
    expect(resolveLedgerSearchDateRange('year_to_date', now)).toEqual({
      dateFrom: '2026-01-01',
      dateTo: '2026-08-27',
    })
    expect(resolveLedgerSearchDateRange('one_year', now)).toEqual({
      dateFrom: '2025-08-27',
      dateTo: '2026-08-27',
    })
    expect(resolveLedgerSearchDateRange('all_time', now)).toEqual({})
    expect(
      resolveLedgerSearchDateRange('custom', now, {
        dateFrom: '2024-01-01',
        dateTo: '2024-12-31',
      }),
    ).toEqual({ dateFrom: '2024-01-01', dateTo: '2024-12-31' })
  })

  it('formats local dates without timezone conversion', () => {
    expect(formatLocalDate(new Date(2026, 0, 3))).toBe('2026-01-03')
  })
})
