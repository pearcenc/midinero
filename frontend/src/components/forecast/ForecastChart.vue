<script lang="ts">
/**
 * Pure option builder for the forecast chart. Kept in a plain `<script>` block
 * (not `<script setup>`) so it can be exported and unit-tested directly.
 *
 * X axis = calendar dates (one tick per day), Y axis = account balance.
 * One line series per selected account plus one area series summing the
 * selected accounts' balances per day ("All accounts").
 */
import type { EChartsOption } from 'echarts'

import type { ForecastAccountSeries } from '@/api/types'
import { formatUsd, maskFormatted, parseAmount } from '@/utils/money'

// Distinct, colorblind-friendly palette. Colors are keyed to an account's index
// in the FULL accounts list, so a line keeps the same color regardless of which
// accounts are toggled off (ECharts defaults to index-based colors, which shift
// whenever the selection changes).
const PALETTE = [
  '#4e79a7',
  '#f28e2b',
  '#e15759',
  '#76b7b2',
  '#59a14f',
  '#edc949',
  '#af7aa1',
  '#ff9da7',
  '#9c755f',
  '#bab0ab',
]
const ALL_ACCOUNTS_COLOR = '#d4a017'
const ALL_ACCOUNTS_NAME = 'All accounts'

// Value-axis labels drop cents so ticks stay compact (`$XX,XXX`); tooltip
// amounts keep them via the app's shared `formatUsd`.
const AXIS_USD = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  maximumFractionDigits: 0,
})

/** One row of ECharts' axis-triggered tooltip callback params. */
interface TooltipParam {
  marker?: string
  seriesName?: string
  axisValueLabel?: string
  axisValue?: string
  value: unknown
}

/**
 * Compose the hover tooltip body. ECharts' axis-triggered tooltip passes either
 * a single series datum or an array; the param is intentionally loosely typed
 * (ECharts' exact callback params type is not exported from the public
 * `echarts` entry) and the shape is narrowed defensively.
 *
 * Two rules the ECharts default cannot give us (#0237): the aggregate leads the
 * rows even though its series is drawn last, and every amount goes through
 * `formatUsd`, so a per-day float sum never renders its binary error. Masked,
 * the same string is redacted digit-by-digit.
 */
function tooltipFormatter(masked: boolean): (params: unknown) => string {
  return (params: unknown): string => {
    const list = (Array.isArray(params) ? params : [params]) as TooltipParam[]
    const ordered = [
      ...list.filter((p) => p.seriesName === ALL_ACCOUNTS_NAME),
      ...list.filter((p) => p.seriesName !== ALL_ACCOUNTS_NAME),
    ]
    const header = ordered[0]?.axisValueLabel ?? ordered[0]?.axisValue ?? ''
    const rows = ordered.map((p) => {
      const raw = Array.isArray(p.value) ? (p.value as [string, number])[1] : p.value
      const amount = formatUsd(typeof raw === 'number' ? raw : Number(raw))
      return `${p.marker ?? ''} ${p.seriesName ?? ''}: ${
        masked ? maskFormatted(amount) : amount
      }`
    })
    return (header ? [header, ...rows] : rows).join('<br/>')
  }
}

function colorForAccount(accounts: ForecastAccountSeries[], accountId: number): string {
  const index = accounts.findIndex((a) => a.account_id === accountId)
  return PALETTE[((index % PALETTE.length) + PALETTE.length) % PALETTE.length]
}

/**
 * The chart's X-axis categories: the union of every daily date across the
 * selected accounts, in calendar order. Exported so the click handler can map a
 * clicked category index back to its date without re-deriving the axis (#0246).
 */
export function axisDates(
  accounts: ForecastAccountSeries[],
  selectedAccountIds: number[],
): string[] {
  const dateSet = new Set<string>()
  for (const acc of accounts) {
    if (!selectedAccountIds.includes(acc.account_id)) continue
    for (const d of acc.daily) dateSet.add(d.date)
  }
  return [...dateSet].sort()
}

/**
 * The two ECharts instance methods the click mapping needs. Narrowed to an
 * interface so the mapping can be tested without a live chart.
 */
export interface PlotGeometry {
  containPixel(target: string, point: [number, number]): boolean
  convertFromPixel(finder: { xAxisIndex: number }, value: number): number
}

/**
 * The X-axis date under a pixel in the plot, or `null` when the point is
 * outside the grid or the axis is empty (#0246).
 *
 * `convertFromPixel` returns a fractional category index and extrapolates past
 * both ends, so the rounded index is clamped into range: a click inside the
 * grid's padding still resolves to the nearest real day.
 */
export function dateAtPixel(
  geometry: PlotGeometry,
  dates: string[],
  point: [number, number],
): string | null {
  if (!dates.length || !geometry.containPixel('grid', point)) return null
  const raw = geometry.convertFromPixel({ xAxisIndex: 0 }, point[0])
  if (typeof raw !== 'number' || Number.isNaN(raw)) return null
  const index = Math.min(Math.max(Math.round(raw), 0), dates.length - 1)
  return dates[index]
}

export function buildOption(
  accounts: ForecastAccountSeries[],
  selectedAccountIds: number[],
  masked = false,
  selectedDate: string | null = null,
): EChartsOption {
  const selected = accounts.filter((a) => selectedAccountIds.includes(a.account_id))
  const dates = axisDates(accounts, selectedAccountIds)

  // Per-day sum of the selected accounts' balances (missing day => 0). Credit
  // cards are included when checked, so a card's balance is part of the filled
  // 'All accounts' net line (a card drawn down reduces available cash).
  const aggregate: [string, number][] = dates.map((date) => {
    let sum = 0
    for (const acc of selected) {
      const point = acc.daily.find((d) => d.date === date)
      sum += point ? parseAmount(point.balance) : 0
    }
    return [date, sum]
  })

  // Each selected account is its own line. A configured credit card's daily
  // series starts at $0 and steps DOWN (cumulative cash outflow) as its two
  // payoff payments land, so it renders as a line below the X-axis ending at
  // the amount owed; an unconfigured card stays flat.
  const series: EChartsOption['series'] = selected.map((acc) => ({
    name: acc.account_name,
    type: 'line',
    data: acc.daily.map((d) => [d.date, parseAmount(d.balance)] as [string, number]),
    showSymbol: false,
    color: colorForAccount(accounts, acc.account_id),
  }))

  // The aggregate area is the cash-flow net line across the selected accounts
  // (banks plus any checked credit cards); it is shown when anything is selected.
  if (selected.length > 0) {
    series.push({
      name: ALL_ACCOUNTS_NAME,
      type: 'line',
      data: aggregate,
      showSymbol: false,
      areaStyle: {},
      color: ALL_ACCOUNTS_COLOR,
      lineStyle: { color: ALL_ACCOUNTS_COLOR },
      markLine: {
        silent: true,
        animation: false,
        symbol: 'none',
        label: { show: false },
        tooltip: { show: false },
        emphasis: { disabled: true },
        lineStyle: { color: '#3d5473', width: 1, type: 'solid' },
        data:
          selectedDate && dates.includes(selectedDate) ? [{ xAxis: selectedDate }] : [],
      },
    })
  }

  // When masking is on, the value-axis labels redact digit-by-digit so the chart
  // honors the global privacy toggle without revealing magnitude; the tooltip
  // formatter applies the same redaction to the amounts it already formats.
  const yAxis = masked
    ? {
        type: 'value' as const,
        axisLabel: {
          formatter: (value: number) => maskFormatted(AXIS_USD.format(value)),
        },
      }
    : { type: 'value' as const }
  const tooltip = { trigger: 'axis' as const, formatter: tooltipFormatter(masked) }

  return {
    grid: { left: 8, right: 8, top: 28, bottom: 8, containLabel: true },
    xAxis: { type: 'category', data: dates, boundaryGap: false },
    yAxis,
    tooltip,
    legend: {
      data: series.map((s) => (s as { name: string }).name),
      top: 0,
      itemGap: 12,
      itemWidth: 12,
      itemHeight: 8,
    },
    series,
  }
}
</script>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { use } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { LineChart } from 'echarts/charts'
import {
  GridComponent,
  LegendComponent,
  MarkLineComponent,
  TooltipComponent,
} from 'echarts/components'
import VChart from 'vue-echarts'

use([
  CanvasRenderer,
  LineChart,
  GridComponent,
  LegendComponent,
  MarkLineComponent,
  TooltipComponent,
])

const props = defineProps<{
  accounts: ForecastAccountSeries[]
  selectedAccountIds: number[]
  /** Redact amount digits on the value axis and tooltip (privacy toggle). */
  maskEnabled?: boolean
  selectedDate?: string | null
}>()

const emit = defineEmits<{
  /** A day on the plot was clicked, as an ISO `YYYY-MM-DD` date (#0246). */
  (e: 'date-click', date: string): void
}>()

const option = computed(() =>
  buildOption(
    props.accounts,
    props.selectedAccountIds,
    props.maskEnabled ?? false,
    props.selectedDate ?? null,
  ),
)

const chart = ref<InstanceType<typeof VChart> | null>(null)

/**
 * Map a raw zrender click to its X-axis date. Uses zrender's click rather than
 * the series' own so the whole plot is a target, not just the pixels a line
 * happens to cover (#0246).
 */
function onPlotClick(event: { offsetX?: number; offsetY?: number }): void {
  const instance = chart.value
  if (!instance || event.offsetX === undefined || event.offsetY === undefined) return
  const date = dateAtPixel(
    instance as PlotGeometry,
    axisDates(props.accounts, props.selectedAccountIds),
    [event.offsetX, event.offsetY],
  )
  if (date) emit('date-click', date)
}
</script>

<template>
  <div data-test="forecast-chart" class="forecast-chart">
    <v-chart ref="chart" :option="option" autoresize @zr:click="onPlotClick" />
  </div>
</template>

<style scoped>
.forecast-chart {
  width: 100%;
  flex: 1;
  min-height: 0;
  /* Clicking a day scrolls the grid below to it (#0246). */
  cursor: pointer;
}
</style>
