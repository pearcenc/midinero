<script setup lang="ts">
/**
 * Cash Flow Forecast view (feature #0027).
 *
 * Loads one projection from the forecast store for the chosen date span and
 * renders the chart (#0029) on top and the grid (#0030) below, then refreshes
 * both after a skip. The span and payoff timing select a server projection.
 * Account toggles (#0032) and row hiding (#0033) filter it locally.
 */
import { LineChart } from '@lucide/vue'
import { computed, onMounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'

import SkipDialog from '@/components/SkipDialog.vue'
import ForecastChart from '@/components/forecast/ForecastChart.vue'
import ForecastGrid from '@/components/forecast/ForecastGrid.vue'
import type { HidePayload } from '@/components/forecast/ForecastGrid.vue'
import { useServerRefresh } from '@/stores/dataSync'
import TitleBarActions from '@/components/TitleBarActions.vue'
import WorkflowHelp from '@/components/WorkflowHelp.vue'
import { getRecurring, skipRecurring } from '@/api/recurring'
import { useIdentityStore } from '@/stores/identity'
import type { RecurringGridRow } from '@/api/types'
import type { RecurringSkipMode } from '@/api/recurring'
import { useForecastStore } from '@/stores/forecast'
import { usePrivacyStore } from '@/stores/privacy'
import { forecastSpan, SPAN_PRESETS } from '@/utils/forecastSpan'
import type { ForecastSpanRange, SpanPreset } from '@/utils/forecastSpan'

const store = useForecastStore()
// Skip is gated and Hide is not, per the gating boundary in
// docs/architecture.md § UI foundation ("Write affordances consult one flag").
const identity = useIdentityStore()
const privacyStore = usePrivacyStore()
const { span, transactions, accounts, bankAccounts, creditCards, loading, loaded } =
  storeToRefs(store)
const { maskEnabled } = storeToRefs(privacyStore)
const error = ref<string | null>(null)

// ---- date span (story #0031) -------------------------------------------------
const preset = ref<SpanPreset>('90')
const fallback = forecastSpan('90', new Date())
const customRange = ref<ForecastSpanRange>(fallback)
const payoffsToday = ref(false)

async function reload(passive = false): Promise<void | false> {
  error.value = null
  try {
    const range = forecastSpan(preset.value, new Date(), customRange.value)
    await store.load(range.start, range.end, passive, payoffsToday.value)
  } catch (err) {
    payoffsToday.value = store.appliedPayoffsToday
    error.value = err instanceof Error ? err.message : String(err)
    return false
  }
}

function setPreset(key: SpanPreset): void {
  preset.value = key
  void reload()
}

function onCustomStart(event: Event): void {
  customRange.value = {
    ...customRange.value,
    start: (event.target as HTMLInputElement).value,
  }
  void reload()
}

function onCustomEnd(event: Event): void {
  customRange.value = {
    ...customRange.value,
    end: (event.target as HTMLInputElement).value,
  }
  void reload()
}

// ---- account on/off toggles (story #0032) -------------------------------------
// All bank and credit-card accounts are on by default.
// The set is initialized once the projection loads and then edited by the
// checkboxes; both the chart and the grid filter on it, so toggling never needs
// a refetch.
const selectedAccountIds = ref<number[]>([])
let selectionInitialized = false
watch(
  accounts,
  (accs) => {
    if (!selectionInitialized && accs.length) {
      selectedAccountIds.value = accs.map((a) => a.account_id)
      selectionInitialized = true
    }
  },
  { immediate: true },
)

function isSelected(accountId: number): boolean {
  return selectedAccountIds.value.includes(accountId)
}

function toggleAccount(accountId: number): void {
  selectedAccountIds.value = isSelected(accountId)
    ? selectedAccountIds.value.filter((id) => id !== accountId)
    : [...selectedAccountIds.value, accountId]
}

// ---- row hiding (story #0033) -------------------------------------------------
const hiddenSeriesArr = computed(() => [...store.hiddenSeries])
const hiddenOccurrencesArr = computed(() => [...store.hiddenOccurrences])

function onHide(p: HidePayload): void {
  if (p.scope === 'series') store.hideSeries(p.itemId)
  else store.hideOccurrence(p.itemId, p.dueDate)
}

function onUnhide(p: HidePayload): void {
  store.showAll(p.itemId)
}

// Chart and grid clicks share a pinned date; chart clicks also scroll the grid.
const gridRef = ref<InstanceType<typeof ForecastGrid> | null>(null)

const selectedDate = ref<string | null>(null)

function onChartDateClick(date: string): void {
  selectedDate.value = date
  gridRef.value?.scrollToDate(date)
}

// ---- skip (reused from the Bills page, #0030) ---------------------------------
const skipTarget = ref<RecurringGridRow | null>(null)

onMounted(() => {
  void reload()
})
useServerRefresh(
  () => reload(true),
  'database',
  () => loading.value,
)

async function openSkip(itemId: number) {
  if (!identity.canWrite) return
  try {
    skipTarget.value = await getRecurring(itemId)
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}

async function confirmSkip(mode: RecurringSkipMode) {
  if (!identity.canWrite) return
  const target = skipTarget.value
  if (!target) return
  skipTarget.value = null
  try {
    await skipRecurring(target.id, mode)
    await reload()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}
</script>

<template>
  <div class="forecast" data-test="forecast-view">
    <header class="mn-title-bar">
      <h1 class="mn-page-title">
        <LineChart :size="18" aria-hidden="true" />
        Cash Flow Forecast
      </h1>
      <WorkflowHelp topic="forecast" />
      <TitleBarActions />
    </header>

    <div class="forecast-body mn-page-body">
      <p v-if="error" class="error" data-test="forecast-error">{{ error }}</p>
      <p v-if="loading" class="muted" data-test="forecast-loading">Loading forecast…</p>

      <template v-if="loaded">
        <div class="account-bar" data-test="forecast-account-bar">
          <div class="date-row">
            <div class="span-presets" data-test="forecast-spans">
              <button
                v-for="p in SPAN_PRESETS"
                :key="p.key"
                type="button"
                class="span-btn"
                :class="{ active: preset === p.key }"
                :data-test="`span-${p.key}`"
                @click="setPreset(p.key)"
              >
                {{ p.label }}
              </button>
            </div>
            <div v-if="preset === 'custom'" class="custom" data-test="forecast-custom">
              <label>
                From
                <input
                  type="date"
                  class="date-input"
                  :value="customRange.start"
                  data-test="custom-start"
                  @change="onCustomStart"
                />
              </label>
              <label>
                To
                <input
                  type="date"
                  class="date-input"
                  :value="customRange.end"
                  data-test="custom-end"
                  @change="onCustomEnd"
                />
              </label>
            </div>
            <p v-if="span" class="span" data-test="forecast-span">
              {{ span.start }} → {{ span.end }}
            </p>
          </div>
          <hr class="account-bar-divider" />
          <div class="account-row">
            <span class="bar-label">Bank accounts</span>
            <label
              v-for="acc in bankAccounts"
              :key="acc.account_id"
              class="account-toggle"
              :data-test="`account-${acc.account_id}`"
            >
              <input
                type="checkbox"
                :checked="isSelected(acc.account_id)"
                @change="toggleAccount(acc.account_id)"
              />
              {{ acc.account_name }}
            </label>
          </div>
          <div v-if="creditCards.length" class="account-row credit-row">
            <span class="bar-label">Credit cards</span>
            <label
              v-for="acc in creditCards"
              :key="acc.account_id"
              class="account-toggle"
              :data-test="`credit-${acc.account_id}`"
            >
              <input
                type="checkbox"
                :checked="isSelected(acc.account_id)"
                @change="toggleAccount(acc.account_id)"
              />
              {{ acc.account_name }}
            </label>
            <label
              class="account-toggle payoff-toggle"
              title="Moves projected credit card payoffs to today."
              data-test="credit-payoffs-today"
            >
              <span aria-hidden="true">(</span>
              <input v-model="payoffsToday" type="checkbox" @change="reload()" />
              <span>Cash net of credit card debt<span aria-hidden="true">)</span></span>
            </label>
          </div>
        </div>
      </template>

      <template v-if="loaded && !loading">
        <section class="panel chart">
          <ForecastChart
            :accounts="store.effectiveAccounts"
            :selected-account-ids="selectedAccountIds"
            :mask-enabled="maskEnabled"
            :selected-date="selectedDate"
            @date-click="onChartDateClick"
          />
        </section>

        <section class="panel grid">
          <ForecastGrid
            ref="gridRef"
            :accounts="accounts"
            :transactions="transactions"
            :selected-account-ids="selectedAccountIds"
            :hidden-series="hiddenSeriesArr"
            :hidden-occurrences="hiddenOccurrencesArr"
            @date-click="selectedDate = $event"
            @skip="openSkip"
            @hide="onHide"
            @unhide="onUnhide"
          />
        </section>
      </template>
    </div>

    <SkipDialog
      v-if="skipTarget"
      :open="true"
      :row="skipTarget"
      @update:open="skipTarget = null"
      @skip="confirmSkip"
    />
  </div>
</template>

<style scoped>
.forecast {
  height: 100%;
  box-sizing: border-box;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 0;
  overflow: hidden;
}
.forecast-body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.span {
  margin: 0 0 0 auto;
  color: var(--color-text-muted);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}
/* Date controls share a single line inside the account card. */
.date-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  row-gap: 4px;
  column-gap: 12px;
  padding: 0;
}
.span-presets {
  display: flex;
  flex-wrap: wrap;
  row-gap: 4px;
  column-gap: 6px;
}
.span-btn {
  padding: 3px 8px;
  font-size: 12px;
  line-height: 1.3;
  border-radius: var(--radius-sm, 4px);
  border: 1px solid var(--color-border);
  background: var(--color-bg);
  color: var(--color-text);
  cursor: pointer;
}
.span-btn.active {
  background: var(--color-accent, var(--color-text));
  color: var(--color-on-accent, #fff);
  border-color: var(--color-accent, var(--color-text));
}
.custom {
  display: flex;
  gap: 12px;
  font-size: 13px;
  color: var(--color-text-muted);
}
.custom label {
  display: flex;
  align-items: center;
  gap: 6px;
}
.date-input {
  padding: 4px 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-bg);
  color: var(--color-text);
}
/* Consolidated control card: dates on top, a divider, then the account
   toggles. */
.account-bar {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 5px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
}
.account-bar-divider {
  width: 100%;
  margin: 0;
  border: none;
  border-top: 1px solid var(--color-border);
}
.account-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  row-gap: 4px;
  column-gap: 14px;
}
.bar-label {
  font-size: 12px;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--color-text-muted);
}
.account-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  cursor: pointer;
}
.account-toggle input {
  accent-color: var(--color-accent, inherit);
}
/* Slight separation between the BANK ACCOUNTS and CREDIT CARDS toggle groups. */
.credit-row {
  margin-top: 3px;
}
.payoff-toggle {
  flex: none;
  gap: 0;
  margin-inline-start: auto;
  white-space: nowrap;
}
.payoff-toggle input {
  margin-inline-end: 6px;
}
.panel {
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  padding: 16px;
}
/* The chart panel fills the available height under the account bar, computed
   from flex-grow ratios (not content): it becomes a flex column whose
   .forecast-chart absorbs the surplus so the chart is as tall as it can be.
   The chart has no heading and the panel is invisible (no background, no
   border) so it blends with the page. */
.panel.chart {
  flex: 2 1 0;
  min-height: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  padding: 0;
  background: transparent;
  border: none;
  border-radius: 0;
}
/* The ledger sits flush inside its border, with a white body and shaded header. */
.panel.grid {
  flex: 1 1 0;
  min-height: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  padding: 0;
  background: var(--color-bg);
}
.error {
  color: var(--color-danger);
  font-size: 14px;
}
.muted {
  color: var(--color-text-muted);
  font-size: 14px;
}
</style>
