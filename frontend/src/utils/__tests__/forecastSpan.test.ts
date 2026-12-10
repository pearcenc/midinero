import { describe, expect, it } from 'vitest'

import { forecastSpan, iso, SPAN_PRESETS } from '@/utils/forecastSpan'

// A fixed "now" makes the preset computations deterministic.
const NOW = new Date(2026, 6, 15) // 2026-07-15

function addDays(d: Date, n: number): Date {
  const out = new Date(d)
  out.setDate(out.getDate() + n)
  return out
}

describe('forecastSpan', () => {
  it('exposes the five preset options', () => {
    expect(SPAN_PRESETS.map((p) => p.key)).toEqual([
      '30',
      '90',
      'ytd',
      '12mo',
      'custom',
    ])
  })

  it('30 days: today through today + 29', () => {
    expect(forecastSpan('30', NOW)).toEqual({
      start: '2026-07-15',
      end: '2026-08-13',
    })
  })

  it('90 days: today through today + 89', () => {
    const end = addDays(NOW, 89)
    expect(forecastSpan('90', NOW)).toEqual({ start: iso(NOW), end: iso(end) })
  })

  it('year to date: Jan 1 of the current year through today', () => {
    expect(forecastSpan('ytd', NOW)).toEqual({
      start: '2026-01-01',
      end: '2026-07-15',
    })
  })

  it('next 12 months: today through the same date next year', () => {
    const end = new Date(NOW)
    end.setMonth(end.getMonth() + 12)
    expect(forecastSpan('12mo', NOW)).toEqual({ start: iso(NOW), end: iso(end) })
  })

  it('custom: returns the explicit range verbatim', () => {
    expect(
      forecastSpan('custom', NOW, { start: '2026-05-01', end: '2026-08-01' }),
    ).toEqual({
      start: '2026-05-01',
      end: '2026-08-01',
    })
  })

  it('calendars against real boundaries (YTD across a year boundary)', () => {
    const jan = new Date(2027, 0, 5)
    expect(forecastSpan('ytd', jan)).toEqual({ start: '2027-01-01', end: '2027-01-05' })
  })
})
