import { describe, expect, it } from 'vitest'

import {
  clampWidth,
  columnOrder,
  gridMinWidth,
  MAX_COLUMN_WIDTH,
  resolveColumns,
  trackList,
  type GridColumnDef,
} from '@/utils/gridColumns'

const DEFS: GridColumnDef[] = [
  { id: 'select', label: '', width: 24, minWidth: 24, fixed: 'start' },
  { id: 'date', label: 'Date', width: 84, minWidth: 72, flex: 1 },
  { id: 'payee', label: 'Payee', width: 160, minWidth: 80, flex: 2 },
  { id: 'cycle', label: 'Cycle', width: 170, minWidth: 120, flex: 1, maxWidth: 200 },
  { id: 'amount', label: 'Amount', width: 100, minWidth: 64, align: 'end' },
  { id: 'actions', label: 'Actions', width: 260, minWidth: 260, fixed: 'end' },
]

const ids = (layout?: Parameters<typeof resolveColumns>[1]) =>
  resolveColumns(DEFS, layout).map((c) => c.id)

describe('resolveColumns with no layout', () => {
  it('keeps the declared order and default tracks', () => {
    const cols = resolveColumns(DEFS)
    expect(cols.map((c) => c.id)).toEqual([
      'select',
      'date',
      'payee',
      'cycle',
      'amount',
      'actions',
    ])
    expect(trackList(cols)).toBe(
      '24px minmax(84px, 1fr) minmax(160px, 2fr) minmax(170px, 200px) 100px 260px',
    )
    expect(cols.every((c) => !c.resized)).toBe(true)
  })

  it('treats null and an empty layout like no layout', () => {
    expect(ids(null)).toEqual(ids())
    expect(ids({})).toEqual(ids())
  })
})

describe('resolveColumns order', () => {
  it('applies a saved order to the movable columns', () => {
    expect(ids({ order: ['amount', 'date', 'payee', 'cycle'] })).toEqual([
      'select',
      'amount',
      'date',
      'payee',
      'cycle',
      'actions',
    ])
  })

  it('ignores an unknown column id', () => {
    expect(ids({ order: ['amount', 'gone', 'date', 'payee', 'cycle'] })).toEqual([
      'select',
      'amount',
      'date',
      'payee',
      'cycle',
      'actions',
    ])
  })

  it('shows a known column the layout omits in its default position', () => {
    // `payee` is new since the layout was saved: it follows `date`, as declared.
    expect(ids({ order: ['cycle', 'date', 'amount'] })).toEqual([
      'select',
      'cycle',
      'date',
      'payee',
      'amount',
      'actions',
    ])
  })

  it('puts an omitted first column first', () => {
    // `cycle` is declared after `payee`, so it goes back in after `payee`.
    expect(columnOrder(DEFS, ['amount', 'payee'])).toEqual([
      'date',
      'amount',
      'payee',
      'cycle',
    ])
    expect(columnOrder(DEFS, ['amount', 'cycle', 'payee'])).toEqual([
      'date',
      'amount',
      'cycle',
      'payee',
    ])
  })

  it('keeps fixed columns at their edge whatever the layout says', () => {
    expect(ids({ order: ['actions', 'amount', 'select', 'date'] })).toEqual([
      'select',
      'amount',
      'date',
      'payee',
      'cycle',
      'actions',
    ])
  })

  it('drops duplicate ids', () => {
    expect(columnOrder(DEFS, ['amount', 'amount', 'date'])).toEqual([
      'amount',
      'date',
      'payee',
      'cycle',
    ])
  })
})

describe('resolveColumns hidden', () => {
  it('hides the named movable columns', () => {
    expect(ids({ hidden: ['payee', 'amount'] })).toEqual([
      'select',
      'date',
      'cycle',
      'actions',
    ])
  })

  it('never hides a fixed column or an unknown id', () => {
    expect(ids({ hidden: ['select', 'actions', 'nope'] })).toEqual(ids())
  })

  it('ignores a hidden list that would hide every movable column', () => {
    expect(ids({ hidden: ['date', 'payee', 'cycle', 'amount'] })).toEqual(ids())
  })
})

describe('resolveColumns widths', () => {
  it('gives a resized column a fixed track at its width', () => {
    const cols = resolveColumns(DEFS, { widths: { payee: 300, amount: 120 } })
    expect(trackList(cols)).toBe(
      '24px minmax(84px, 1fr) 300px minmax(170px, 200px) 120px 260px',
    )
    expect(cols.find((c) => c.id === 'payee')).toMatchObject({
      resized: true,
      floor: 300,
    })
  })

  it('clamps a saved width to the column minimum and the global maximum', () => {
    const cols = resolveColumns(DEFS, { widths: { date: 5, payee: 99999 } })
    expect(cols.find((c) => c.id === 'date')!.track).toBe('72px')
    expect(cols.find((c) => c.id === 'payee')!.track).toBe(`${MAX_COLUMN_WIDTH}px`)
  })

  it('ignores widths for fixed, unknown and non-numeric entries', () => {
    const cols = resolveColumns(DEFS, {
      widths: { select: 90, nope: 50, date: Number.NaN },
    })
    expect(trackList(cols)).toBe(trackList(resolveColumns(DEFS)))
  })

  it('rounds widths to whole pixels', () => {
    expect(clampWidth(DEFS[1], 100.6)).toBe(101)
  })
})

describe('gridMinWidth', () => {
  it('sums floors, gaps and padding', () => {
    const cols = resolveColumns(DEFS)
    // 24 + 84 + 160 + 170 + 100 + 260 = 798; five gaps of 8; padding 24.
    expect(gridMinWidth(cols, { gap: 8, padding: 24 })).toBe(798 + 40 + 24)
  })

  it('follows hidden and resized columns', () => {
    const cols = resolveColumns(DEFS, { hidden: ['cycle'], widths: { payee: 200 } })
    expect(gridMinWidth(cols, { gap: 0, padding: 0 })).toBe(24 + 84 + 200 + 100 + 260)
  })

  it('never goes below the grid floor', () => {
    const cols = resolveColumns(DEFS, { hidden: ['payee', 'cycle', 'amount'] })
    expect(gridMinWidth(cols, { gap: 0, padding: 0, minTotal: 780 })).toBe(780)
  })
})

describe('an always-shown column (#0439)', () => {
  const WITH_ACTIONS: GridColumnDef[] = [
    { id: 'payee', label: 'Payee', width: 160, minWidth: 80, flex: 1 },
    { id: 'amount', label: 'Amount', width: 100, minWidth: 64 },
    { id: 'actions', label: 'Actions', width: 260, minWidth: 260, alwaysShown: true },
  ]

  it('moves like any other column, so columns can sit after it', () => {
    expect(
      resolveColumns(WITH_ACTIONS, { order: ['payee', 'actions', 'amount'] }).map(
        (c) => c.id,
      ),
    ).toEqual(['payee', 'actions', 'amount'])
  })

  it('is never hidden', () => {
    expect(
      resolveColumns(WITH_ACTIONS, { hidden: ['actions', 'amount'] }).map((c) => c.id),
    ).toEqual(['payee', 'actions'])
  })

  it('resizes, never below its minimum', () => {
    const cols = resolveColumns(WITH_ACTIONS, { widths: { actions: 100 } })
    expect(cols.find((c) => c.id === 'actions')!.track).toBe('260px')
  })
})
