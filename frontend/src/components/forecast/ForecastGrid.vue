<script lang="ts">
/**
 * Pure lookup behind "click the chart, scroll the grid" (#0246): the index of
 * the first row projected on or after `date`. Rows are sorted by projection date, so
 * a click on a day with no projected transaction lands on the next one that has
 * any; a click past the last row returns -1 and the grid does not move.
 *
 * Kept in a plain `<script>` block so it can be unit-tested directly, matching
 * ForecastChart's option builder.
 */
export function rowIndexForDate(dates: string[], date: string): number {
  return dates.findIndex((d) => d >= date)
}

/** How far a Hide reaches: this occurrence only, or the whole series (#0033). */
export type HideScope = 'occurrence' | 'series'
export interface HidePayload {
  itemId: number
  dueDate: string
  scope: HideScope
}
</script>

<script setup lang="ts">
import { SKIP_TOOLTIP } from '@/utils/workflowHelp'
/**
 * Projected-transaction grid for the cash-flow forecast (story #0028, with the
 * hide slice #0033). Presentational: it filters to the selected accounts, sorts
 * by projection date, grays out hidden rows, and surfaces Skip / Hide actions to the
 * parent — it does not touch state.
 *
 * Hide is deliberate and distinct from Skip (#0030): a hidden occurrence or
 * series is a view-local, display-time filter (the parent owns the store
 * mutation), so the row is grayed and drops out of the chart's math but the
 * underlying schedule is untouched.
 */
import { computed, nextTick, ref } from 'vue'

import type { ForecastAccountSeries, ForecastTransaction } from '@/api/types'
import { formatCents, formatMoney, parseAmount } from '@/utils/money'
import { forecastRows } from '@/utils/forecastRows'
import { useIdentityStore } from '@/stores/identity'
import GridCells from '@/components/grid/GridCells'
import GridFrame from '@/components/grid/GridFrame.vue'
import GridHeaderCells from '@/components/grid/GridHeaderCells.vue'
import { useGridColumns } from '@/components/grid/useGridColumns'
import type { GridColumnDef } from '@/utils/gridColumns'

// The grid's columns (#0436); header and rows share their tracks. The grid
// keeps its 780px floor and scrolls sideways below it.
const COLUMNS: GridColumnDef[] = [
  { id: 'date', label: 'Date', width: 100, minWidth: 80, flex: 1 },
  { id: 'payee', label: 'Payee', width: 160, minWidth: 80, flex: 2 },
  { id: 'account', label: 'Account', width: 100, minWidth: 60, flex: 1 },
  {
    id: 'actions',
    label: 'Actions',
    width: 110,
    minWidth: 90,
    align: 'end',
    srOnlyLabel: true,
  },
  { id: 'amount', label: 'Amount', width: 100, minWidth: 64, align: 'end' },
  { id: 'balance', label: 'Balance', width: 120, minWidth: 64, align: 'end' },
]
const grid = useGridColumns('forecast', COLUMNS, { gap: 8, padding: 24, minTotal: 780 })
const { columns, minWidth, rowStyle } = grid

// A projected transaction whose item_id is negative is either a **future-dated
// register entry** (issue #0036: the ledger row is projected as a discrete
// transaction at its date, with item_id = -ledger-entry-id so it never collides
// with a recurring series' positive id) or a **credit-card payoff payment**
// (kind='credit_payment', the reserved huge-magnitude id). Neither is a
// schedule occurrence, so neither offers a Skip action.
function isRegisterRow(t: ForecastTransaction): boolean {
  return t.item_id < 0
}

/** A synthetic credit-card statement payoff — display-only, no actions. */
function isCreditPayment(t: ForecastTransaction): boolean {
  return t.kind === 'credit_payment'
}

const props = withDefaults(
  defineProps<{
    accounts?: ForecastAccountSeries[]
    transactions: ForecastTransaction[]
    selectedAccountIds: number[]
    hiddenSeries?: number[]
    hiddenOccurrences?: string[]
  }>(),
  {
    accounts: () => [],
    hiddenSeries: () => [],
    hiddenOccurrences: () => [],
  },
)

const emit = defineEmits<{
  (e: 'date-click', date: string): void
  (e: 'skip', itemId: number): void
  (e: 'hide', payload: HidePayload): void
  (e: 'unhide', payload: HidePayload): void
}>()

const hiddenSeriesSet = computed(() => new Set(props.hiddenSeries))
const hiddenOccurrencesSet = computed(() => new Set(props.hiddenOccurrences))

function rowKey(t: ForecastTransaction): string {
  return `${t.item_id}:${t.due_date}:${t.account_id}`
}

function isRowHidden(t: ForecastTransaction): boolean {
  return (
    hiddenSeriesSet.value.has(t.item_id) ||
    hiddenOccurrencesSet.value.has(`${t.item_id}:${t.due_date}`)
  )
}

const mergedRows = computed(() =>
  forecastRows(
    props.transactions,
    props.accounts,
    props.selectedAccountIds,
    props.hiddenSeries,
    props.hiddenOccurrences,
  ).map(({ transaction: t, balanceCents }) => ({
    key: rowKey(t),
    date: t.projection_date,
    t,
    balanceCents,
  })),
)

// Skip and Hide/Show sit in the same action cell and are gated differently on
// purpose: Skip writes, Hide does not. This is the worked example behind the
// gating boundary in docs/architecture.md § UI foundation ("Write affordances
// consult one flag"); see it, not this comment, for the rule (#0188, #0192).
const identity = useIdentityStore()

// The occurrence currently showing its hide menu (keyed by ``item:due`` format).
const openMenu = ref<string | null>(null)

function toggleMenu(t: ForecastTransaction): void {
  const key = rowKey(t)
  openMenu.value = openMenu.value === key ? null : key
}

function hideScope(t: ForecastTransaction, scope: HideScope): void {
  openMenu.value = null
  emit('hide', { itemId: t.item_id, dueDate: t.due_date, scope })
}

function show(t: ForecastTransaction): void {
  openMenu.value = null
  emit('unhide', { itemId: t.item_id, dueDate: t.due_date, scope: 'series' })
}

// ---- scroll to a date (story #0246) ------------------------------------------
// The parent calls `scrollToDate` from the chart's click; the grid owns the
// scroll because it owns the scroll container and the row order.
const scrollEl = ref<HTMLElement | null>(null)
// The row the last chart click landed on. It stays marked rather than fading,
// so the clicked day remains a reference point while the rows around it are
// read; the next click moves it.
const targetedKey = ref<string | null>(null)

function selectRow(key: string, date: string): void {
  targetedKey.value = key
  emit('date-click', date)
}

function scrollToDate(date: string): void {
  const index = rowIndexForDate(
    mergedRows.value.map((r) => r.date),
    date,
  )
  if (index < 0) return
  targetedKey.value = mergedRows.value[index].key

  void nextTick(() => {
    const container = scrollEl.value
    const row = container?.querySelectorAll('tbody tr')[index]
    if (!container || !(row instanceof HTMLElement)) return
    // Offset by the sticky header so the row lands below it, not under it.
    const headerHeight = container.querySelector('thead')?.clientHeight ?? 0
    const delta =
      row.getBoundingClientRect().top - container.getBoundingClientRect().top
    container.scrollTop += delta - headerHeight
  })
}

defineExpose({ scrollToDate })
</script>

<template>
  <GridFrame v-if="mergedRows.length" :grid="grid" class="forecast-frame">
    <div ref="scrollEl" class="scroll" data-test="forecast-grid">
      <table
        class="grid"
        aria-label="Projected transactions"
        :style="{ minWidth: minWidth + 'px' }"
      >
        <thead>
          <tr :style="rowStyle">
            <GridHeaderCells :grid="grid" tag="th" />
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="(row, idx) in mergedRows"
            :key="row.key"
            :class="{
              'grid-row--alt': idx % 2 === 0,
              hidden: isRowHidden(row.t),
              targeted: targetedKey === row.key,
            }"
            :data-test="`forecast-row-${row.t.item_id}`"
            tabindex="0"
            :aria-selected="targetedKey === row.key"
            :style="rowStyle"
            @click="selectRow(row.key, row.date)"
            @keydown.enter.self.prevent="selectRow(row.key, row.date)"
            @keydown.space.self.prevent="selectRow(row.key, row.date)"
            @contextmenu.prevent="
              isCreditPayment(row.t) ? undefined : toggleMenu(row.t)
            "
          >
            <GridCells :columns="columns">
              <template #date>
                <td>
                  {{ row.date }}
                  <span
                    v-if="row.t.due_date < row.t.projection_date"
                    class="overdue"
                    data-test="overdue"
                    :title="`Overdue · due ${row.t.due_date}`"
                  >
                    Overdue · due {{ row.t.due_date }}
                  </span>
                </td>
              </template>
              <template #payee>
                <td class="payee" :title="row.t.payee">
                  {{ row.t.payee }}
                  <span
                    v-if="row.t.kind === 'credit_payment'"
                    class="payoff-badge"
                    data-test="payoff-badge"
                    >payoff</span
                  >
                  <span
                    v-if="isRowHidden(row.t)"
                    class="hidden-badge"
                    data-test="hidden-badge"
                    >hidden</span
                  >
                </td>
              </template>
              <template #account>
                <td class="account" :title="row.t.account_name">
                  {{ row.t.account_name }}
                </td>
              </template>
              <template #actions>
                <td class="actions" @click.stop>
                  <template v-if="isCreditPayment(row.t)">
                    <!-- A credit-card payoff has no Skip/Hide actions. -->
                  </template>
                  <template v-else>
                    <button
                      v-if="identity.canWrite && !isRegisterRow(row.t)"
                      type="button"
                      class="mn-btn mn-btn--sm mn-btn--ghost"
                      :data-test="`skip-${row.t.item_id}`"
                      :title="SKIP_TOOLTIP"
                      :aria-description="SKIP_TOOLTIP"
                      @click="emit('skip', row.t.item_id)"
                    >
                      Skip
                    </button>
                    <span class="hide-wrap">
                      <button
                        type="button"
                        class="mn-btn mn-btn--sm mn-btn--ghost"
                        :data-test="
                          isRowHidden(row.t)
                            ? `show-${row.t.item_id}`
                            : `hide-${row.t.item_id}`
                        "
                        @click="isRowHidden(row.t) ? show(row.t) : toggleMenu(row.t)"
                      >
                        {{ isRowHidden(row.t) ? 'Show' : 'Hide' }}
                      </button>
                      <span
                        v-if="openMenu === rowKey(row.t) && !isRowHidden(row.t)"
                        class="menu"
                        data-test="hide-menu"
                      >
                        <button
                          type="button"
                          class="menu-item"
                          :data-test="`hide-occ-${row.t.item_id}`"
                          @click="hideScope(row.t, 'occurrence')"
                        >
                          Hide occurrence
                        </button>
                        <button
                          type="button"
                          class="menu-item"
                          :data-test="`hide-series-${row.t.item_id}`"
                          @click="hideScope(row.t, 'series')"
                        >
                          Hide series
                        </button>
                      </span>
                    </span>
                  </template>
                </td>
              </template>
              <template #amount>
                <td class="amount">
                  {{ formatMoney(parseAmount(row.t.amount)) }}
                </td>
              </template>
              <template #balance>
                <td
                  class="amount"
                  :class="{
                    negative: row.balanceCents !== null && row.balanceCents < 0n,
                  }"
                  data-test="running-balance"
                >
                  {{ row.balanceCents === null ? '' : formatCents(row.balanceCents) }}
                </td>
              </template>
            </GridCells>
          </tr>
        </tbody>
      </table>
    </div>
  </GridFrame>
  <p v-else class="empty" data-test="forecast-grid">No projected transactions</p>
</template>

<style scoped>
.forecast-frame {
  flex: 1;
  min-height: 0;
}
.scroll {
  flex: 1;
  min-height: 0;
  overflow: auto;
}
.grid {
  display: block;
  width: 100%;
  border-spacing: 0;
  background: var(--color-bg);
  color: var(--color-text);
  font-size: 12.5px;
  line-height: 1.35;
}
.grid thead,
.grid tbody {
  display: block;
}
.grid tr {
  display: grid;
  /* Tracks bound inline from the shared column model. */
  align-items: center;
  gap: 8px;
  height: 36px;
  padding: 0 12px;
  border-bottom: 1px solid var(--color-border);
}
.grid th,
.grid td {
  min-width: 0;
  padding: 0;
  text-align: left;
}
.grid thead {
  position: sticky;
  top: 0;
  z-index: 2;
  background: var(--color-surface);
  color: var(--color-text-muted);
  font-size: 12px;
  font-weight: 600;
  line-height: 1.5;
  text-transform: uppercase;
  letter-spacing: 0.03em;
}
.grid thead tr {
  height: auto;
  padding: 7px 12px;
}
.grid .payee,
.grid .account {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.grid tbody tr {
  cursor: pointer;
}
.grid td.amount {
  font-family: var(--font-mono);
  white-space: nowrap;
}
/* Zebra striping by RENDER index (alternate rows get the shared alt tint),
   stable under the date sort, matching the ledger/bills parity. */
.grid tbody tr.grid-row--alt {
  background: var(--color-row-alt);
}
.grid .amount {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
/* The row a chart click scrolled to, marked so the jump is visible (#0246).
   Overrides the zebra tint, hence the higher specificity. */
.grid tbody tr.targeted,
.grid tbody tr.targeted.grid-row--alt {
  background: var(--color-accent-tint, var(--color-row-alt));
  box-shadow: inset 3px 0 0 var(--color-accent);
}
/* A hidden row is grayed out (still visible) and dropped from the chart math. */
.grid tr.hidden td {
  opacity: 0.45;
  text-decoration: line-through;
}
.hidden-badge {
  margin-left: 8px;
  padding: 1px 6px;
  border-radius: var(--radius-sm, 4px);
  background: var(--color-muted-bg, rgba(0, 0, 0, 0.06));
  font-size: 10px;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  text-decoration: none;
  white-space: nowrap;
}
/* A synthetic credit-card payoff badge — distinct tint from the muted hidden badge. */
.payoff-badge {
  margin-left: 8px;
  padding: 1px 6px;
  border-radius: var(--radius-sm, 4px);
  background: var(--color-accent-bg, rgba(0, 0, 0, 0.08));
  font-size: 10px;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  white-space: nowrap;
}
.grid .actions {
  text-align: right;
  white-space: nowrap;
}
.menu-item {
  padding: 5px 12px;
  font-size: 12px;
  border-radius: var(--radius-md);
  border: 1px solid var(--color-border);
  background: var(--color-bg);
  color: var(--color-text);
  cursor: pointer;
}
.hide-wrap {
  position: relative;
  display: inline-block;
  margin-left: 8px;
}
.menu {
  position: absolute;
  right: 0;
  top: calc(100% + 4px);
  z-index: 10;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 150px;
  padding: 4px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  box-shadow: var(--shadow-md, 0 4px 12px rgba(0, 0, 0, 0.15));
}
.menu-item {
  border: none;
  background: transparent;
  text-align: left;
}
.menu-item:hover {
  background: var(--color-hover-bg, rgba(0, 0, 0, 0.05));
}
.negative {
  color: var(--color-danger);
}
.overdue {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--color-danger);
  font-size: 10px;
  line-height: 1.2;
}
.empty {
  padding: 16px;
  color: var(--color-text-muted, inherit);
}
</style>
