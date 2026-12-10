import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import BudgetChart, {
  BUDGET_BAR_WIDTH,
  budgetChartHeight,
  buildBudgetOption,
  describeDifference,
  selectBudgetRows,
  translucent,
} from '@/components/BudgetChart.vue'
import type { EChartsOption } from 'echarts'
import type { BudgetChartRow } from '@/components/BudgetChart.vue'

function row(
  label_id: number | null,
  name: string,
  color: string,
  budgeted: string,
  actual: string,
): BudgetChartRow {
  return {
    label_id,
    name,
    color,
    budgeted,
    actual,
  }
}

const food = row(1, 'Food', '#2563eb', '40.00', '12.35')
const rent = row(2, 'Rent', '#dc2626', '100.00', '100.00')
// Budget only: insurance is planned but nothing was spent yet.
const insurance = row(3, 'Insurance', '#059669', '75.00', '0.00')
// Actual only: no bill carries this label.
const dining = row(4, 'Dining', '#7c3aed', '0.00', '60.00')
const rows = [food, rent, insurance, dining]

interface Datum {
  value: number
  itemStyle: { color: string; borderColor?: string; borderWidth?: number }
}
interface Series {
  name: string
  data: Datum[]
  label: { formatter: (params: { value?: unknown }) => string }
}

function seriesOf(option: EChartsOption): Series[] {
  return option.series as Series[]
}
function categories(option: EChartsOption): string[] {
  return (option.yAxis as { data: string[] }).data
}
function tooltip(option: EChartsOption, dataIndex: number): string {
  const formatter = (option.tooltip as { formatter: (params: unknown) => string })
    .formatter
  return formatter([{ dataIndex }, { dataIndex }])
}

describe('buildBudgetOption', () => {
  it('draws Budgeted then Actual, both in the label color, Budgeted lighter', () => {
    const option = buildBudgetOption([rent], [2])
    const [budgeted, actual] = seriesOf(option)
    expect(budgeted.name).toBe('Budgeted')
    expect(actual.name).toBe('Actual')
    expect(actual.data).toEqual([{ value: 100, itemStyle: { color: '#dc2626' } }])
    expect(budgeted.data).toEqual([
      {
        value: 100,
        itemStyle: {
          color: 'rgba(220, 38, 38, 0.28)',
          borderColor: '#dc2626',
          borderWidth: 1.5,
        },
      },
    ])
  })

  it('draws compact, touching bar pairs and grows the chart per label', () => {
    const series = buildBudgetOption(rows, [1, 2, 3, 4]).series as Array<{
      barWidth: number
      barGap: string
    }>
    expect(series.map((s) => [s.barWidth, s.barGap])).toEqual([
      [BUDGET_BAR_WIDTH, '0%'],
      [BUDGET_BAR_WIDTH, '0%'],
    ])
    expect(BUDGET_BAR_WIDTH).toBe(14)
    expect(budgetChartHeight(4) - budgetChartHeight(3)).toBe(2 * BUDGET_BAR_WIDTH + 6)
  })

  it('sorts labels by the larger of budgeted and actual, descending', () => {
    const option = buildBudgetOption(rows, [1, 2, 3, 4])
    expect(categories(option)).toEqual(['Rent', 'Insurance', 'Dining', 'Food'])
    expect(seriesOf(option)[0].data.map((d) => d.value)).toEqual([100, 75, 0, 40])
    expect(seriesOf(option)[1].data.map((d) => d.value)).toEqual([100, 0, 60, 12.35])
  })

  it('keeps a budget-only label and an actual-only label on the chart', () => {
    const option = buildBudgetOption([insurance, dining], [3, 4])
    expect(categories(option)).toEqual(['Insurance', 'Dining'])
    const [budgeted, actual] = seriesOf(option)
    expect(budgeted.data[0].value).toBe(75)
    expect(actual.data[0].value).toBe(0)
    expect(budgeted.data[0].itemStyle.borderWidth).toBe(1.5)
    expect(budgeted.data[1].value).toBe(0)
    // A zero budget draws no outline sliver at the axis.
    expect(budgeted.data[1].itemStyle.borderWidth).toBe(0)
    expect(actual.data[1].value).toBe(60)
    // A zero bar gets no figure beside it.
    expect(actual.label.formatter({ value: 0 })).toBe('')
    expect(budgeted.label.formatter({ value: 75 })).toBe('$75.00')
  })

  it('handles an empty selection', () => {
    expect(categories(buildBudgetOption(rows, []))).toEqual([])
  })

  it('always charts the no-label row and ranks it with the labels (#0194)', () => {
    const unlabelled = row(null, '[No Label]', '#64748b', '0.00', '50.00')
    expect(categories(buildBudgetOption([...rows, unlabelled], [1, 2]))).toEqual([
      'Rent',
      '[No Label]',
      'Food',
    ])
    expect(categories(buildBudgetOption([...rows, unlabelled], []))).toEqual([
      '[No Label]',
    ])
  })

  it('shows budgeted, actual and the difference in the tooltip', () => {
    const option = buildBudgetOption(rows, [1, 2, 3, 4])
    // Index 3 is Food: 40.00 budgeted, 12.35 actual.
    expect(tooltip(option, 3)).toBe(
      '<strong>Food</strong><br/>Budgeted: $40.00<br/>Actual: $12.35<br/>' +
        'Difference: $27.65 under budget',
    )
    expect(tooltip(option, 2)).toContain('Difference: $60.00 over budget')
    expect(tooltip(option, 0)).toContain('Difference: On budget')
    expect(tooltip(option, 99)).toBe('')
  })

  it('escapes a label name in the tooltip', () => {
    const option = buildBudgetOption([row(5, '<b>x</b>', '#000', '1.00', '1.00')], [5])
    expect(tooltip(option, 0)).toContain('<strong>&lt;b&gt;x&lt;/b&gt;</strong>')
  })

  it('masks the axis labels, bar labels and tooltip figures', () => {
    const option = buildBudgetOption(rows, [1, 2, 3, 4], true)
    const axis = (option.xAxis as { axisLabel: { formatter: (v: number) => string } })
      .axisLabel
    expect(axis.formatter(250)).toBe('$X,XXX.XX')
    for (const series of seriesOf(option)) {
      expect(series.label.formatter({ value: 12.35 })).toBe('$X,XXX.XX')
    }
    const text = tooltip(option, 3)
    expect(text).not.toMatch(/\d/)
    expect(text).toContain('Budgeted: $X,XXX.XX')
    expect(text).toContain('Difference: $X,XXX.XX under budget')

    const plain = buildBudgetOption(rows, [1, 2, 3, 4], false)
    expect(
      (
        plain.xAxis as { axisLabel: { formatter: (v: number) => string } }
      ).axisLabel.formatter(250),
    ).toBe('$250.00')
  })

  it('makes the category labels clickable, not only the bars (#0195)', () => {
    const option = buildBudgetOption(rows, [1, 2])
    expect((option.yAxis as { triggerEvent?: boolean }).triggerEvent).toBe(true)
  })

  it('takes text colors from the design tokens it is given', () => {
    const option = buildBudgetOption(rows, [1], false, {
      text: '#eeeeee',
      muted: '#aaaaaa',
      border: '#333333',
      surface: '#111111',
    })
    expect((option.yAxis as { axisLabel: { color: string } }).axisLabel.color).toBe(
      '#eeeeee',
    )
    expect((option.xAxis as { axisLabel: { color: string } }).axisLabel.color).toBe(
      '#aaaaaa',
    )
    expect((option.tooltip as { backgroundColor: string }).backgroundColor).toBe(
      '#111111',
    )
  })
})

describe('selectBudgetRows', () => {
  it('resolves to the same rows, in the same order, as the option drew', () => {
    const drawn = selectBudgetRows(rows, [1, 2, 3, 4])
    expect(drawn.map((r) => r.name)).toEqual(
      categories(buildBudgetOption(rows, [1, 2, 3, 4])),
    )
    expect(selectBudgetRows(rows, [])).toEqual([])
  })
})

describe('translucent', () => {
  it('lightens hex colors and leaves anything else alone', () => {
    expect(translucent('#fff', 0.5)).toBe('rgba(255, 255, 255, 0.5)')
    expect(translucent('#2563eb', 0.28)).toBe('rgba(37, 99, 235, 0.28)')
    expect(translucent('teal', 0.28)).toBe('teal')
  })
})

describe('describeDifference', () => {
  it('compares in whole cents', () => {
    const display = (value: number) => value.toFixed(2)
    expect(describeDifference(row(1, 'a', '#000', '0.30', '0.10'), display)).toBe(
      '0.20 under budget',
    )
  })
})

describe('BudgetChart', () => {
  it('emits the row for a click on either bar or on its label (#0195)', async () => {
    const wrapper = mount(BudgetChart, {
      props: { rows, selectedLabelIds: [1, 2, 3, 4] },
    })
    // vue-echarts binds the `onClick` attr straight to the chart's click event,
    // so calling it with ECharts-shaped params is the production path.
    const chart = wrapper.findComponent({ name: 'Echarts' })
    const click = chart.vm.$.vnode.props?.onClick as (params: unknown) => void

    // Category 0 is Rent: a Budgeted (series 0) and an Actual (series 1) click.
    click({ componentType: 'series', seriesIndex: 0, dataIndex: 0 })
    click({ componentType: 'series', seriesIndex: 1, dataIndex: 0 })
    // Insurance has only a budgeted bar; its click still resolves.
    click({ componentType: 'series', seriesIndex: 0, dataIndex: 1 })
    click({ componentType: 'yAxis', value: 'Food' })
    click({ componentType: 'series', seriesIndex: 1, dataIndex: 99 })
    click({ componentType: 'yAxis', value: 'Missing' })
    await wrapper.vm.$nextTick()

    expect(wrapper.emitted('select')?.map(([r]) => (r as BudgetChartRow).name)).toEqual(
      ['Rent', 'Rent', 'Insurance', 'Food'],
    )
  })
})
