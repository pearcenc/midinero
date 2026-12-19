<script setup lang="ts">
import { ChartBar, Check, X } from '@lucide/vue'
import { computed, nextTick, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import TitleBarActions from '@/components/TitleBarActions.vue'
import BudgetChart, {
  BUDGET_SERIES,
  type BudgetChartRow,
} from '@/components/BudgetChart.vue'
import { getBudget, type BudgetResponse } from '@/api/budget'
import { updateLabelSpendingVisibility } from '@/api/recurring'
import { useLabelsStore } from '@/stores/labels'
import { useLedgerSearchStore } from '@/stores/ledgerSearch'
import { useServerRefresh } from '@/stores/dataSync'
import { useIdentityStore } from '@/stores/identity'
import { usePrivacyStore } from '@/stores/privacy'
import {
  BUDGET_RANGE_PRESETS,
  resolveBudgetDateRange,
  type BudgetRangePreset,
} from '@/utils/budgetDateRange'
import { formatMoney, parseAmount } from '@/utils/money'
import { formatLocalDate } from '@/utils/ledgerSearchDateRange'

const router = useRouter()
const labels = useLabelsStore()
const identity = useIdentityStore()
const privacy = usePrivacyStore()
const search = useLedgerSearchStore()
const rangePresets = [
  ...BUDGET_RANGE_PRESETS.filter((range) =>
    ['30_days', '90_days', 'year_to_date', '12_months'].includes(range.key),
  ).map((range) => ({
    ...range,
    label: range.key === '12_months' ? 'Last 12 months' : range.label,
  })),
  { key: 'custom' as const, label: 'Custom' },
]
const preset = ref<BudgetRangePreset | 'custom'>('90_days')
const initialRange = resolveBudgetDateRange('90_days')
const customStart = ref(initialRange.dateFrom ?? '')
const customEnd = ref(initialRange.dateTo ?? '')
const today = () => formatLocalDate(new Date())
const data = ref<BudgetResponse | null>(null)
const loading = ref(false)
const saving = ref(false)
const error = ref<string | null>(null)
const preferenceError = ref<string | null>(null)
const showLabelModal = ref(false)
const chooser = ref<HTMLElement | null>(null)
const chooserButton = ref<HTMLButtonElement | null>(null)
const draftIds = ref<number[]>([])
let requestId = 0
const spendingRows = computed(() =>
  (data.value?.rows ?? []).filter((row) => row.direction === 'outflow'),
)
const labelRows = computed(() => {
  const ids = new Set(spendingRows.value.map((row) => row.label_id))
  return labels.labels.filter((item) => ids.has(item.id))
})
const selectedLabelIds = computed(() =>
  labelRows.value.filter((item) => item.spending_visible).map((item) => item.id),
)
const rows = computed<BudgetChartRow[]>(() =>
  spendingRows.value.map((row) => ({
    label_id: row.label_id,
    name: row.label_name,
    color: row.color ?? '#64748b',
    budgeted: row.planned,
    actual: row.actual,
  })),
)
const selectedRows = computed(() =>
  rows.value.filter(
    (row) => row.label_id === null || selectedLabelIds.value.includes(row.label_id),
  ),
)
const oneTimeBills = computed(() =>
  (data.value?.one_time ?? []).filter((item) => item.direction === 'outflow'),
)
const money = (value: string) => formatMoney(parseAmount(value))

async function load(passive = false) {
  const id = ++requestId
  if (!passive) {
    loading.value = true
    error.value = null
  }
  try {
    const range =
      preset.value === 'custom'
        ? { dateFrom: customStart.value, dateTo: customEnd.value }
        : resolveBudgetDateRange(preset.value)
    if (
      preset.value === 'custom' &&
      (!range.dateFrom ||
        !range.dateTo ||
        range.dateFrom > range.dateTo ||
        range.dateTo > today())
    ) {
      throw new Error('Choose a valid date range ending today or earlier.')
    }
    const [result] = await Promise.all([
      getBudget(range.dateFrom, range.dateTo),
      passive ? undefined : labels.load(),
    ])
    if (id === requestId) data.value = result
  } catch (err) {
    if (id === requestId && !passive) {
      error.value = err instanceof Error ? err.message : String(err)
      data.value = null
    }
    return false
  } finally {
    if (id === requestId) loading.value = false
  }
}
function changePreset(key: BudgetRangePreset | 'custom') {
  preset.value = key
  void load()
}
function drillDownToSearch(selected: BudgetChartRow) {
  if (!data.value || loading.value) return
  search.applyFilters({
    dateRange: 'custom',
    dateFrom: data.value.start,
    dateTo: data.value.end,
    labelScope: selected.label_id === null ? 'unlabelled' : String(selected.label_id),
    budgetDirection: 'outflow',
  })
  void router.push({ name: 'ledger-search' })
}
const chooserRows = ref<typeof labelRows.value>([])
async function openLabelModal() {
  if (!identity.canWrite) return
  preferenceError.value = null
  draftIds.value = [...selectedLabelIds.value]
  chooserRows.value = labelRows.value
  showLabelModal.value = true
  await nextTick()
  chooser.value?.focus()
}
async function closeChooser() {
  if (saving.value) return
  showLabelModal.value = false
  await nextTick()
  chooserButton.value?.focus()
}
function toggleDraft(id: number) {
  draftIds.value = draftIds.value.includes(id)
    ? draftIds.value.filter((value) => value !== id)
    : [...draftIds.value, id]
}
function trapTab(event: KeyboardEvent) {
  const controls = Array.from(
    chooser.value?.querySelectorAll<HTMLElement>(
      'input:not([disabled]), button:not([disabled])',
    ) ?? [],
  )
  if (!controls.length) return
  event.preventDefault()
  const current = controls.indexOf(document.activeElement as HTMLElement)
  controls[
    (current + (event.shiftKey ? -1 : 1) + controls.length) % controls.length
  ].focus()
}
async function confirmLabels() {
  if (!identity.canWrite || saving.value) return
  saving.value = true
  preferenceError.value = null
  try {
    const updated = await updateLabelSpendingVisibility(
      chooserRows.value.map(({ id }) => ({
        id,
        spending_visible: draftIds.value.includes(id),
      })),
    )
    labels.labels = labels.labels.map((item) => ({
      ...item,
      ...updated.find((changed) => changed.id === item.id),
    }))
    saving.value = false
    await closeChooser()
  } catch (err) {
    preferenceError.value = err instanceof Error ? err.message : String(err)
  } finally {
    saving.value = false
  }
}
onMounted(() => void load())
useServerRefresh(
  () => load(true),
  'database',
  () => loading.value || showLabelModal.value || saving.value,
)
</script>

<template>
  <section class="budget-view" data-test="budget-view">
    <header class="mn-title-bar">
      <h1 class="mn-page-title">
        <ChartBar :size="18" aria-hidden="true" />
        Budget
      </h1>
      <TitleBarActions />
    </header>
    <div class="budget-body mn-page-body">
      <p v-if="error" class="error" data-test="budget-error">{{ error }}</p>
      <div class="control-card">
        <div class="date-row">
          <div
            class="span-presets"
            role="group"
            aria-label="Period"
            data-test="budget-range"
          >
            <button
              v-for="range in rangePresets"
              :key="range.key"
              type="button"
              class="span-btn"
              :class="{ active: preset === range.key }"
              :aria-pressed="preset === range.key"
              :data-test="`budget-range-${range.key}`"
              @click="changePreset(range.key)"
            >
              {{ range.label }}
            </button>
          </div>
          <div v-if="preset === 'custom'" class="custom" data-test="budget-custom">
            <label>
              From
              <input
                v-model="customStart"
                type="date"
                class="date-input"
                :max="customEnd && customEnd < today() ? customEnd : today()"
                data-test="budget-custom-start"
                @change="load()"
              />
            </label>
            <label>
              To
              <input
                v-model="customEnd"
                type="date"
                class="date-input"
                :min="customStart"
                :max="today()"
                data-test="budget-custom-end"
                @change="load()"
              />
            </label>
          </div>
          <p v-if="data && !loading && !error" class="span" data-test="budget-span">
            {{ data.start }} → {{ data.end }}
          </p>
        </div>
        <hr class="control-divider" />
        <div class="controls">
          <button
            v-if="identity.canWrite"
            ref="chooserButton"
            type="button"
            class="mn-btn mn-btn--ghost"
            :disabled="loading"
            data-test="choose-budget-labels"
            @click="openLabelModal"
          >
            Choose labels ({{ selectedLabelIds.length }})
          </button>
          <div class="legend" aria-hidden="true">
            <span class="legend-item"
              ><span class="swatch swatch--budgeted" />{{ BUDGET_SERIES[0] }}</span
            >
            <span class="legend-item"
              ><span class="swatch swatch--actual" />{{ BUDGET_SERIES[1] }}</span
            >
          </div>
          <p
            v-if="data && !error && !loading"
            class="note budget-note"
            data-test="budget-note"
          >
            Budgeted is the daily average of current bills for the next 12 months,
            multiplied by the days in this period.
          </p>
        </div>
      </div>
      <p v-if="loading" class="placeholder" data-test="budget-loading">Loading…</p>
      <p
        v-else-if="!error && !selectedRows.length"
        class="placeholder"
        data-test="budget-empty"
      >
        No budget or spending to display for the selected labels and period.
      </p>
      <BudgetChart
        v-else-if="!error"
        :rows="rows"
        :selected-label-ids="selectedLabelIds"
        :mask-enabled="privacy.maskEnabled"
        @select="drillDownToSearch"
      />
      <footer v-if="data && !error && !loading && oneTimeBills.length" class="notes">
        <div v-if="oneTimeBills.length" data-test="budget-one-time">
          <p class="note">One-time bills, not included in the budget:</p>
          <ul class="one-time-list">
            <li
              v-for="item in oneTimeBills"
              :key="`${item.item_id}-${item.due_date}`"
              data-test="budget-one-time-row"
            >
              <span class="one-time-payee">{{ item.payee }}</span>
              <span class="one-time-date">{{ item.due_date }}</span>
              <span class="one-time-amount">{{ money(item.amount) }}</span>
            </li>
          </ul>
        </div>
      </footer>
    </div>

    <div
      v-if="identity.canWrite && showLabelModal"
      class="modal-backdrop"
      data-test="budget-label-modal"
      role="dialog"
      aria-modal="true"
      aria-labelledby="budget-label-modal-title"
      @click.self="closeChooser"
      @keydown.esc.prevent.stop="closeChooser"
      @keydown.tab="trapTab"
    >
      <div ref="chooser" class="label-modal" tabindex="-1">
        <h2 id="budget-label-modal-title">Choose labels</h2>
        <p v-if="preferenceError" role="alert" data-test="budget-label-error">
          {{ preferenceError }}
        </p>
        <div class="label-list" data-test="budget-label-list">
          <label v-for="row in chooserRows" :key="row.id" class="label-choice">
            <input
              type="checkbox"
              :disabled="saving"
              :data-test="`budget-label-choice-${row.id}`"
              :checked="draftIds.includes(row.id)"
              @change="toggleDraft(row.id)"
            />
            <span>{{ row.name }}</span>
          </label>
        </div>
        <div class="modal-actions">
          <button
            type="button"
            class="mn-btn mn-btn--ghost"
            data-test="cancel-budget-labels"
            :disabled="saving"
            @click="closeChooser"
          >
            <X :size="14" aria-hidden="true" /> Cancel
          </button>
          <button
            type="button"
            class="mn-btn mn-btn--primary"
            data-test="confirm-budget-labels"
            :disabled="saving"
            @click="confirmLabels"
          >
            <Check :size="14" aria-hidden="true" /> Apply
          </button>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.budget-view {
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.budget-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 16px;
}
.controls > .mn-btn {
  height: 32px;
  background: #fff;
  color: #1e293b;
}
.legend {
  display: flex;
  gap: 16px;
  font-size: 12px;
  color: var(--color-text-muted);
}
.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.budget-note {
  font-size: 12px;
  color: var(--color-text-muted);
}
.swatch {
  width: 14px;
  height: 10px;
  border-radius: 2px;
  border: 1.5px solid var(--color-text-muted);
}
.swatch--budgeted {
  background: color-mix(in srgb, var(--color-text-muted) 28%, transparent);
}
.swatch--actual {
  background: var(--color-text-muted);
}
.control-card {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 5px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
}
.control-divider {
  width: 100%;
  margin: 0;
  border: none;
  border-top: 1px solid var(--color-border);
}
.date-row {
  display: flex;
  align-items: center;
  gap: 12px;
  overflow-x: auto;
}
.span-presets {
  display: flex;
  flex: none;
  gap: 6px;
}
.span-btn {
  padding: 3px 8px;
  font-size: 12px;
  line-height: 1.3;
  white-space: nowrap;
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
  flex: none;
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
.span {
  flex: none;
  margin: 0 0 0 auto;
  color: var(--color-text-muted);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}
.placeholder {
  padding: 32px;
  text-align: center;
  color: var(--color-text-muted);
}
.error {
  color: var(--color-danger);
}
.notes {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12px;
  color: var(--color-text-muted);
}
.note {
  margin: 0;
}
.one-time-list {
  list-style: none;
  margin: 4px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.one-time-list li {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto auto;
  gap: 16px;
  max-width: 480px;
  color: var(--color-text);
}
.one-time-payee {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.one-time-date,
.one-time-amount {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
}
.one-time-amount {
  text-align: right;
}
.modal-backdrop {
  position: fixed;
  inset: 0;
  display: grid;
  place-items: center;
  padding: 24px;
  background: rgb(0 0 0 / 45%);
  z-index: 20;
}
.label-modal {
  width: min(760px, 100%);
  max-height: min(80vh, 680px);
  display: flex;
  flex-direction: column;
  padding: 20px;
  border-radius: var(--radius-md);
  background: var(--color-surface);
  box-shadow: var(--shadow-2);
}
.label-list {
  min-height: 0;
  overflow-y: auto;
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px 16px;
  padding: 8px 0 16px;
}
.label-choice {
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 6px;
  overflow: hidden;
}
.label-choice span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.modal-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  border-top: 1px solid var(--color-border);
  padding-top: 16px;
}
@media (max-width: 640px) {
  .label-list {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
