import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import ForecastChart, {
  axisDates,
  buildOption,
  dateAtPixel,
} from '@/components/forecast/ForecastChart.vue'
import type { PlotGeometry } from '@/components/forecast/ForecastChart.vue'

import type { ForecastAccountSeries } from '@/api/types'
import type { EChartsOption } from 'echarts'

// The shared test setup (src/test/setup.ts) stubs most Canvas 2D methods for
// ECharts' measurement path, but zrender's painter also calls a few it omits
// (e.g. `clip`) when a mounted chart actually paints under jsdom. Give the
// canvas a Proxy that no-ops any method so real mounting does not crash.
Object.defineProperty(HTMLCanvasElement.prototype, 'getContext', {
  configurable: true,
  value: () =>
    new Proxy(
      {},
      {
        get: (_target, prop) => {
          if (prop === 'measureText') {
            return (text: string) => ({ width: String(text).length * 8 })
          }
          return typeof prop === 'string' ? () => undefined : undefined
        },
      },
    ),
})

// Simple integral decimal values so per-day sums are exact in binary floats.
const accounts: ForecastAccountSeries[] = [
  {
    account_id: 10,
    account_name: 'Checking',
    kind: 'checking',
    current_balance: '100',
    daily: [
      { date: '2026-02-01', balance: '100' },
      { date: '2026-02-02', balance: '200' },
    ],
  },
  {
    account_id: 20,
    account_name: 'Credit Card',
    kind: 'credit',
    current_balance: '-25',
    daily: [
      { date: '2026-02-01', balance: '-25' },
      { date: '2026-02-02', balance: '-25' },
    ],
  },
]

interface TestSeries {
  name: string
  type: string
  data: [string, number][]
  areaStyle?: Record<string, unknown>
  color?: string
}

function getSeries(option: EChartsOption): TestSeries[] {
  const s = option.series
  if (!s) return []
  return (Array.isArray(s) ? s : [s]) as unknown as TestSeries[]
}

describe('buildOption', () => {
  it('builds one line series per selected account named by account_name', () => {
    const option = buildOption(accounts, [10, 20])
    const series = getSeries(option)

    const lines = series.filter((s) => s.type === 'line' && !s.areaStyle)
    expect(lines.map((s) => s.name)).toEqual(['Checking', 'Credit Card'])
    expect(lines[0].data).toEqual([
      ['2026-02-01', 100],
      ['2026-02-02', 200],
    ])
    expect(lines[1].data).toEqual([
      ['2026-02-01', -25],
      ['2026-02-02', -25],
    ])
  })

  it('includes a checked credit card in the aggregate area (banks + cards)', () => {
    const option = buildOption(accounts, [10, 20])
    const series = getSeries(option)

    // Account 20 is a credit card; checking it pulls its balance into the
    // cash-flow 'All accounts' net: 100 + (-25) = 75, 200 + (-25) = 175.
    const area = series.find((s) => s.name === 'All accounts')
    expect(area).toBeDefined()
    expect(area!.type).toBe('line')
    expect(area!.areaStyle).toBeDefined()
    expect(area!.data).toEqual([
      ['2026-02-01', 75],
      ['2026-02-02', 175],
    ])
  })

  it('draws a checked credit card as a flat line that also fills the aggregate', () => {
    const option = buildOption(accounts, [20])
    const series = getSeries(option)

    expect(series.map((s) => s.name)).toEqual(['Credit Card', 'All accounts'])
    // The card line is flat at its current balance (-25)...
    expect(series[0].data).toEqual([
      ['2026-02-01', -25],
      ['2026-02-02', -25],
    ])
    // ...and a credit-only selection still shows the filled net line at -25.
    const area = series.find((s) => s.name === 'All accounts')!
    expect(area.areaStyle).toBeDefined()
    expect(area.data).toEqual([
      ['2026-02-01', -25],
      ['2026-02-02', -25],
    ])
  })

  it('excludes deselected accounts', () => {
    const option = buildOption(accounts, [10])
    const series = getSeries(option)

    const names = series.map((s) => s.name)
    expect(names).toEqual(['Checking', 'All accounts'])

    const area = series.find((s) => s.name === 'All accounts')!
    expect(area.data).toEqual([
      ['2026-02-01', 100],
      ['2026-02-02', 200],
    ])
  })

  it('renders a credit card two-payoff daily series stepping down from 0 and folds it into the aggregate', () => {
    // A configured card's daily line is non-flat: 0 -> -200 -> -1000 (two
    // payoff payments as a cumulative cash outflow). It renders below the
    // X-axis starting at $0 and ends at the full amount owed.
    const steppedCredit: ForecastAccountSeries[] = [
      {
        account_id: 20,
        account_name: 'Credit Card',
        kind: 'credit',
        current_balance: '0.00',
        daily: [
          { date: '2026-02-01', balance: '0.00' },
          { date: '2026-02-02', balance: '-200' },
          { date: '2026-02-03', balance: '-1000' },
        ],
      },
    ]
    const option = buildOption(steppedCredit, [20])
    const series = getSeries(option)

    const card = series.find((s) => s.name === 'Credit Card')!
    expect(card.data).toEqual([
      ['2026-02-01', 0],
      ['2026-02-02', -200],
      ['2026-02-03', -1000],
    ])
    // The checked card's payoff is part of the 'All accounts' net area.
    const area = series.find((s) => s.name === 'All accounts')!
    expect(area.areaStyle).toBeDefined()
    expect(area.data).toEqual([
      ['2026-02-01', 0],
      ['2026-02-02', -200],
      ['2026-02-03', -1000],
    ])
  })

  it('does not crash with an empty selection', () => {
    const option = buildOption(accounts, [])
    const series = getSeries(option)

    expect(series).toHaveLength(0)
  })

  it('keeps each account line the same color regardless of toggle state', () => {
    // The account list is fixed; only the selection changes. A toggled-off
    // account is removed by index alone, so index-based colors would shift.
    const both = getSeries(buildOption(accounts, [10, 20]))
    const onlyChecking = getSeries(buildOption(accounts, [10]))
    const onlyCredit = getSeries(buildOption(accounts, [20]))

    const color = (s: TestSeries[]) => s.find((x) => x.name === 'Checking')!.color
    expect(color(both)).toBeDefined()
    expect(color(both)).toBe(color(onlyChecking))

    const creditColor = (s: TestSeries[]) =>
      s.find((x) => x.name === 'Credit Card')!.color
    expect(creditColor(both)).toBe(creditColor(onlyCredit))

    // Two distinct accounts never share a color.
    expect(color(both)).not.toBe(creditColor(both))
  })

  it('gives the aggregate area series a fixed color', () => {
    const area = getSeries(buildOption(accounts, [10, 20])).find(
      (s) => s.name === 'All accounts',
    )!
    expect(area.color).toBe('#d4a017')
    expect(area.color).toBe(
      getSeries(buildOption(accounts, [10])).find((s) => s.name === 'All accounts')!
        .color,
    )
  })
})

describe('buildOption (masked)', () => {
  it('redacts value-axis labels when masked', () => {
    const option = buildOption(accounts, [10, 20], true)
    const yAxis = option.yAxis as {
      type: string
      axisLabel?: { formatter?: (value: number) => string }
    }
    expect(yAxis.type).toBe('value')
    expect(yAxis.axisLabel?.formatter).toBeDefined()
    expect(yAxis.axisLabel!.formatter!(12345)).toBe('$X,XXX')
  })

  it('redacts tooltip amounts when masked', () => {
    const option = buildOption(accounts, [10, 20], true)
    const tooltip = option.tooltip as {
      trigger: string
      formatter?: (params: never) => string
    }
    expect(tooltip.trigger).toBe('axis')
    expect(tooltip.formatter).toBeDefined()

    const html = tooltip.formatter!([
      { marker: '<span>m</span>', seriesName: 'Checking', value: ['2026-02-01', 100] },
      {
        marker: '<span>m</span>',
        seriesName: 'All accounts',
        value: ['2026-02-01', 75],
      },
    ] as never)
    expect(html).toContain('Checking')
    expect(html).toContain('All accounts')
    expect(html.match(/\$X,XXX\.XX/g)).toHaveLength(2)
    expect(html).not.toContain('100')
  })

  it('leaves the yAxis untouched when not masked (default)', () => {
    const option = buildOption(accounts, [10, 20])
    const yAxis = option.yAxis as { type: string; axisLabel?: unknown }
    expect(yAxis).toEqual({ type: 'value' })
    expect(yAxis.axisLabel).toBeUndefined()
  })
})

describe('buildOption tooltip', () => {
  function formatterFor(masked: boolean): (params: never) => string {
    const tooltip = buildOption(accounts, [10, 20], masked) as {
      tooltip: { trigger: string; formatter: (params: never) => string }
    } & EChartsOption
    expect(tooltip.tooltip.trigger).toBe('axis')
    return tooltip.tooltip.formatter
  }

  // The aggregate series is pushed last so it draws over the account lines; the
  // tooltip must still lead with it (#0237).
  // A real ECharts marker is an empty, styled span; the assertions strip tags.
  const hoverParams = [
    {
      marker: '<span style="background:#4e79a7"></span>',
      seriesName: 'Checking',
      axisValueLabel: '2026-02-01',
      value: ['2026-02-01', 100],
    },
    {
      marker: '<span style="background:#f28e2b"></span>',
      seriesName: 'Credit Card',
      axisValueLabel: '2026-02-01',
      value: ['2026-02-01', -25],
    },
    {
      marker: '<span style="background:#d4a017"></span>',
      seriesName: 'All accounts',
      axisValueLabel: '2026-02-01',
      value: ['2026-02-01', 75],
    },
  ]

  it('puts the aggregate row first, above the per-account rows', () => {
    const rows = formatterFor(false)(hoverParams as never).split('<br/>')

    expect(rows[0]).toBe('2026-02-01')
    expect(rows.slice(1).map((r) => r.replace(/<[^>]*>/g, '').trim())).toEqual([
      'All accounts: $75.00',
      'Checking: $100.00',
      'Credit Card: -$25.00',
    ])
  })

  it('keeps the aggregate first when masked', () => {
    const rows = formatterFor(true)(hoverParams as never).split('<br/>')

    expect(rows[0]).toBe('2026-02-01')
    expect(rows[1]).toContain('All accounts')
    expect(rows[1]).toContain('$X,XXX.XX')
  })

  it('renders a float-summed aggregate at two decimals', () => {
    // 1234.56 + 789.01 + -45.67 + 0.1 === 1977.9999999999998 in binary floats;
    // ECharts' default formatter would print every digit of it (#0237).
    const sum = 1234.56 + 789.01 + -45.67 + 0.1
    expect(String(sum)).toBe('1977.9999999999998')

    const html = formatterFor(false)([
      { seriesName: 'All accounts', value: ['2026-02-01', sum] },
    ] as never)

    expect(html).toContain('$1,978.00')
    expect(html).not.toContain('1977.99')
  })

  it('formats a plain (non-tuple) datum and omits the header when absent', () => {
    const html = formatterFor(false)([
      { seriesName: 'Checking', value: 100.5 },
    ] as never)

    expect(html).toBe(' Checking: $100.50')
  })
})

describe('ForecastChart', () => {
  it('renders the chart container with data-test="forecast-chart"', () => {
    const wrapper = mount(ForecastChart, {
      props: { accounts, selectedAccountIds: [10, 20] },
    })

    expect(wrapper.find('[data-test="forecast-chart"]').exists()).toBe(true)
  })

  it('renders without crashing when nothing is selected', () => {
    const wrapper = mount(ForecastChart, {
      props: { accounts, selectedAccountIds: [] },
    })

    expect(wrapper.find('[data-test="forecast-chart"]').exists()).toBe(true)
  })
})

// ---- click a day, scroll the grid to it (story #0246) -----------------------

describe('axisDates', () => {
  it("unions the selected accounts' days in calendar order", () => {
    expect(axisDates(accounts, [10, 20])).toEqual(['2026-02-01', '2026-02-02'])
  })

  it('ignores days that belong only to a deselected account', () => {
    const extra: ForecastAccountSeries[] = [
      ...accounts,
      {
        account_id: 30,
        account_name: 'Savings',
        kind: 'savings',
        current_balance: '5',
        daily: [{ date: '2026-01-31', balance: '5' }],
      },
    ]

    expect(axisDates(extra, [10])).toEqual(['2026-02-01', '2026-02-02'])
    expect(axisDates(extra, [10, 30])).toEqual([
      '2026-01-31',
      '2026-02-01',
      '2026-02-02',
    ])
  })

  it('is empty when nothing is selected', () => {
    expect(axisDates(accounts, [])).toEqual([])
  })
})

describe('dateAtPixel', () => {
  const dates = ['2026-02-01', '2026-02-02', '2026-02-03']

  function geometry(index: number, inGrid = true): PlotGeometry {
    return {
      containPixel: () => inGrid,
      convertFromPixel: () => index,
    }
  }

  it('resolves a pixel to the date of its category index', () => {
    expect(dateAtPixel(geometry(1), dates, [50, 50])).toBe('2026-02-02')
  })

  it('rounds a fractional index to the nearest day', () => {
    expect(dateAtPixel(geometry(1.6), dates, [50, 50])).toBe('2026-02-03')
    expect(dateAtPixel(geometry(1.4), dates, [50, 50])).toBe('2026-02-02')
  })

  it('clamps an index ECharts extrapolated past either end', () => {
    expect(dateAtPixel(geometry(-0.4), dates, [50, 50])).toBe('2026-02-01')
    expect(dateAtPixel(geometry(3.2), dates, [50, 50])).toBe('2026-02-03')
  })

  it('ignores a click outside the plot area', () => {
    expect(dateAtPixel(geometry(1, false), dates, [0, 0])).toBeNull()
  })

  it('ignores a click when the axis has no days', () => {
    expect(dateAtPixel(geometry(0), [], [50, 50])).toBeNull()
  })

  it('ignores a conversion that came back as NaN', () => {
    expect(dateAtPixel(geometry(Number.NaN), dates, [50, 50])).toBeNull()
  })
})

describe('pinned forecast date', () => {
  function marker(date: string | null) {
    const option = buildOption(accounts, [10, 20], false, date)
    const series = option.series as { markLine?: Record<string, unknown> }[]
    return { option, marker: series.at(-1)?.markLine }
  }

  it('draws one silent line without labels and preserves the hover tooltip', () => {
    const { option, marker: line } = marker('2026-02-02')
    expect(line).toMatchObject({
      silent: true,
      symbol: 'none',
      label: { show: false },
      tooltip: { show: false },
      data: [{ xAxis: '2026-02-02' }],
    })
    expect(option.tooltip).toMatchObject({
      trigger: 'axis',
      formatter: expect.any(Function),
    })
  })

  it('moves the marker and clears it when no date or an out-of-range date is selected', () => {
    expect(marker('2026-02-01').marker?.data).toEqual([{ xAxis: '2026-02-01' }])
    expect(marker(null).marker?.data).toEqual([])
    expect(marker('2027-01-01').marker?.data).toEqual([])
  })
})
