import { describe, expect, it } from 'vitest'

import { addMonths, projectEnd } from '@/utils/cadence'

describe('addMonths', () => {
  it('steps calendar months and clamps to the target month end', () => {
    // Jan 31 2026 -> Feb 28 (short month clamp).
    const out = addMonths(new Date(2026, 0, 31), 1)
    expect(out.getFullYear()).toBe(2026)
    expect(out.getMonth()).toBe(1)
    expect(out.getDate()).toBe(28)
    // Jul 31 -> Aug 31 (target month has the day).
    const aug = addMonths(new Date(2026, 6, 31), 1)
    expect(aug.getDate()).toBe(31)
    // Year wrap: Nov + 4 months -> Mar next year.
    const wrap = addMonths(new Date(2026, 10, 15), 4)
    expect(wrap.getFullYear()).toBe(2027)
    expect(wrap.getMonth()).toBe(2)
    expect(wrap.getDate()).toBe(15)
  })
})

describe('projectEnd', () => {
  it('end for a one-transaction series is the first due date', () => {
    expect(projectEnd('2026-01-15', { months: 1, days: 0 }, 1)).toBe('2026-01-15')
  })

  it('projects monthly steps with month-end clamping', () => {
    // Jan 31 + 2 monthly steps (3 transactions) -> Mar 31.
    expect(projectEnd('2026-01-31', { months: 1, days: 0 }, 3)).toBe('2026-03-31')
  })

  it('applies every-4-months steps', () => {
    // Jan 15 + 2 steps of 4 months (3 transactions) -> Sep 15.
    expect(projectEnd('2026-01-15', { months: 4, days: 0 }, 3)).toBe('2026-09-15')
  })

  it('applies day-step frequencies', () => {
    // Jan 1 + 2 steps of 7 days (3 transactions) -> Jan 15.
    expect(projectEnd('2026-01-01', { months: 0, days: 7 }, 3)).toBe('2026-01-15')
  })
})

it('preserves the series anchor when its current month is shorter', () => {
  expect(projectEnd('2026-02-28', { months: 1, days: 0 }, 3, 31)).toBe('2026-04-30')
  expect(projectEnd('2026-02-28', { months: 0, days: 7 }, 2, 31)).toBe('2026-03-07')
})
