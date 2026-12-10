<script lang="ts">
import type { EChartsOption } from 'echarts'

export interface BudgetChartRow {
  label_id: number | null
  name: string
  color: string
  budgeted: string
  actual: string
}
import { formatUsd, maskFormatted, parseAmount } from '@/utils/money'

/** Series order: the plan first, then what happened (top to bottom in a pair). */
export const BUDGET_SERIES = ['Budgeted', 'Actual'] as const

/** Text and surface colors read from the design tokens; empty means ECharts' own. */
export interface BudgetChartTheme {
  text?: string
  muted?: string
  border?: string
  surface?: string
}

const BUDGETED_FILL_ALPHA = 0.28

/**
 * The rows this chart draws, in category order (top to bottom).
 *
 * Exported because a click arrives as a bar index or an axis-label value, and
 * both have to resolve back to the same row the option was built from (#0378).
 */
export function selectBudgetRows(
  rows: BudgetChartRow[],
  selectedLabelIds: number[],
): BudgetChartRow[] {
  // The no-label row (null id) is always drawn when present (#0378).
  const larger = (row: BudgetChartRow): number =>
    Math.max(parseAmount(row.budgeted), parseAmount(row.actual))
  return rows
    .filter((row) => row.label_id === null || selectedLabelIds.includes(row.label_id))
    .sort(
      (left, right) =>
        larger(right) - larger(left) ||
        left.name.localeCompare(right.name) ||
        (left.label_id ?? 0) - (right.label_id ?? 0),
    )
}

/** A `#rgb`/`#rrggbb` color at `alpha`; any other color string is returned as is. */
export function translucent(color: string, alpha: number): string {
  const match = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(color.trim())
  if (!match) return color
  const hex =
    match[1].length === 3
      ? match[1]
          .split('')
          .map((digit) => digit + digit)
          .join('')
      : match[1]
  const [r, g, b] = [0, 2, 4].map((at) => parseInt(hex.slice(at, at + 2), 16))
  return `rgba(${r}, ${g}, ${b}, ${alpha})`
}

function escapeHtml(text: string): string {
  return text.replace(
    /[&<>"']/g,
    (character) =>
      ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[
        character
      ]!,
  )
}

/** Whole cents of a decimal string, so the difference is exact. */
function cents(value: string): number {
  return Math.round(parseAmount(value) * 100)
}

/** Budgeted minus actual, worded as under or over budget. */
export function describeDifference(
  row: BudgetChartRow,
  display: (value: number) => string,
): string {
  const diff = cents(row.budgeted) - cents(row.actual)
  if (diff === 0) return 'On budget'
  return diff > 0
    ? `${display(diff / 100)} under budget`
    : `${display(-diff / 100)} over budget`
}

// Each label's two bars touch; labels are separated by the category gap.
export const BUDGET_BAR_WIDTH = 14
const CATEGORY_GAP = 6
// Grid padding plus the value axis under the bars.
const CHART_CHROME = 56

/** The chart's pixel height for ``count`` labels; the page scrolls past it. */
export function budgetChartHeight(count: number): number {
  return count * (2 * BUDGET_BAR_WIDTH + CATEGORY_GAP) + CHART_CHROME
}

export function buildBudgetOption(
  rows: BudgetChartRow[],
  selectedLabelIds: number[],
  masked = false,
  theme: BudgetChartTheme = {},
): EChartsOption {
  const selected = selectBudgetRows(rows, selectedLabelIds)
  const display = (value: number): string => {
    const formatted = formatUsd(value)
    return masked ? maskFormatted(formatted) : formatted
  }
  const barLabel = {
    show: true,
    position: 'right' as const,
    fontSize: 12,
    color: theme.muted || undefined,
    // A zero bar draws nothing, so it gets no figure either.
    formatter: (params: { value?: unknown }) => {
      const value = Number(params.value ?? 0)
      return value === 0 ? '' : display(value)
    },
  }
  return {
    grid: { left: 12, right: 100, top: 12, bottom: 12, containLabel: true },
    xAxis: {
      type: 'value',
      axisLabel: {
        formatter: display,
        color: theme.muted || undefined,
        hideOverlap: true,
      },
      splitLine: theme.border ? { lineStyle: { color: theme.border } } : undefined,
    },
    // triggerEvent makes the label name itself clickable, not only its bars.
    yAxis: {
      type: 'category',
      data: selected.map((row) => row.name),
      inverse: true,
      triggerEvent: true,
      axisLabel: { color: theme.text || undefined },
    },
    tooltip: {
      trigger: 'axis',
      confine: true,
      axisPointer: { type: 'shadow' },
      backgroundColor: theme.surface || undefined,
      borderColor: theme.border || undefined,
      textStyle: theme.text ? { color: theme.text } : undefined,
      formatter: (params: unknown) => {
        const first = (Array.isArray(params) ? params[0] : params) as
          { dataIndex?: number } | undefined
        const row = selected[first?.dataIndex ?? -1]
        if (!row) return ''
        return [
          `<strong>${escapeHtml(row.name)}</strong>`,
          `Budgeted: ${display(parseAmount(row.budgeted))}`,
          `Actual: ${display(parseAmount(row.actual))}`,
          `Difference: ${describeDifference(row, display)}`,
        ].join('<br/>')
      },
    },
    series: [
      {
        name: BUDGET_SERIES[0],
        type: 'bar',
        barWidth: BUDGET_BAR_WIDTH,
        barGap: '0%',
        // Lighter fill with a full-strength outline, so it pairs with Actual;
        // a zero budget gets no outline, which would draw as a stray sliver.
        data: selected.map((row) => {
          const value = parseAmount(row.budgeted)
          return {
            value,
            itemStyle: {
              color: translucent(row.color, BUDGETED_FILL_ALPHA),
              borderColor: row.color,
              borderWidth: value === 0 ? 0 : 1.5,
            },
          }
        }),
        label: barLabel,
      },
      {
        name: BUDGET_SERIES[1],
        type: 'bar',
        barWidth: BUDGET_BAR_WIDTH,
        barGap: '0%',
        data: selected.map((row) => ({
          value: parseAmount(row.actual),
          itemStyle: { color: row.color },
        })),
        label: barLabel,
      },
    ],
  }
}
</script>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { use } from 'echarts/core'
import { BarChart } from 'echarts/charts'
import { CanvasRenderer } from 'echarts/renderers'
import { GridComponent, TooltipComponent } from 'echarts/components'
import VChart from 'vue-echarts'

use([BarChart, CanvasRenderer, GridComponent, TooltipComponent])

const props = defineProps<{
  rows: BudgetChartRow[]
  selectedLabelIds: number[]
  maskEnabled?: boolean
}>()

const emit = defineEmits<{ select: [row: BudgetChartRow] }>()

interface ChartClickParams {
  componentType?: string
  dataIndex?: number
  value?: unknown
}

/**
 * Resolve a click on either bar or the category label back to its row.
 *
 * Both series share the category index, so a bar click from either resolves
 * the same way; an axis-label click carries only the name.
 */
function onChartClick(params: ChartClickParams): void {
  const selected = selectBudgetRows(props.rows, props.selectedLabelIds)
  const row =
    params.componentType === 'yAxis'
      ? selected.find((candidate) => candidate.name === params.value)
      : selected[params.dataIndex ?? -1]
  if (row) emit('select', row)
}

const root = ref<HTMLElement | null>(null)
const theme = ref<BudgetChartTheme>({})
let scheme: MediaQueryList | null = null

/** Re-read the design tokens, so canvas text follows the page's color scheme. */
function readTheme(): void {
  if (!root.value) return
  const styles = getComputedStyle(root.value)
  const token = (name: string): string => styles.getPropertyValue(name).trim()
  theme.value = {
    text: token('--color-text'),
    muted: token('--color-text-muted'),
    border: token('--color-border'),
    surface: token('--color-surface'),
  }
}

onMounted(() => {
  readTheme()
  scheme = window.matchMedia?.('(prefers-color-scheme: dark)') ?? null
  scheme?.addEventListener?.('change', readTheme)
})

onBeforeUnmount(() => scheme?.removeEventListener?.('change', readTheme))

const chartHeight = computed(() =>
  budgetChartHeight(selectBudgetRows(props.rows, props.selectedLabelIds).length),
)

const option = computed(() =>
  buildBudgetOption(
    props.rows,
    props.selectedLabelIds,
    props.maskEnabled ?? false,
    theme.value,
  ),
)
</script>

<template>
  <div ref="root" class="budget-chart" data-test="budget-chart">
    <v-chart
      class="chart"
      :style="{ height: `${chartHeight}px` }"
      :option="option"
      autoresize
      @click="onChartClick"
    />
  </div>
</template>

<style scoped>
.budget-chart {
  width: 100%;
  flex: none;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.chart {
  flex: none;
}
</style>
