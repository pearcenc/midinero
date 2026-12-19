<script setup lang="ts">
/**
 * Edit individual occurrences (#0320): the series' next 24 due dates, each with
 * its own amount. An amount that differs from the series amount is an override;
 * Save writes every changed row in one request, Cancel writes nothing.
 */
import { RotateCcw } from '@lucide/vue'
import { computed, ref, watch } from 'vue'

import { useServerRefresh } from '@/stores/dataSync'
import LabelPill from '@/components/LabelPill.vue'
import { listOccurrences, setOccurrenceAmounts } from '@/api/recurring'
import { centsOf, formatMoney, parseAmount } from '@/utils/money'

import type { OccurrenceAmountEdit, RecurringGridRow } from '@/api/types'

const props = defineProps<{
  open: boolean
  row: RecurringGridRow
}>()

const emit = defineEmits<{
  (e: 'update:open', open: boolean): void
  (e: 'saved'): void
}>()

interface DraftRow {
  dueDate: string
  pending: boolean
  original: string
  // A number input's v-model yields a number once edited.
  amount: string | number
}

const seriesAmount = ref('')
const rows = ref<DraftRow[]>([])
const loading = ref(false)
const saving = ref(false)
const error = ref<string | null>(null)

const payeeLabel = computed(() =>
  props.row.kind === 'deposit' ? 'Receive from' : 'Pay to',
)
const accountLabel = computed(() =>
  props.row.kind === 'deposit' ? 'Deposit to' : 'Pay from',
)
const seriesCents = computed(() => centsOf(seriesAmount.value))

function isOverridden(row: DraftRow): boolean {
  const cents = centsOf(String(row.amount))
  return cents !== null && cents !== seriesCents.value
}

function isInvalid(row: DraftRow): boolean {
  const cents = centsOf(String(row.amount))
  return cents === null || cents === 0
}

function isChanged(row: DraftRow): boolean {
  return centsOf(String(row.amount)) !== centsOf(row.original)
}

let occurrenceRead = 0
async function load(passive = false) {
  const current = ++occurrenceRead
  error.value = null
  loading.value = true
  if (!passive) rows.value = []
  try {
    const result = await listOccurrences(props.row.id)
    if (
      current !== occurrenceRead ||
      !props.open ||
      (passive && rows.value.some(isChanged))
    )
      return
    seriesAmount.value = result.series_amount
    rows.value = result.occurrences.map((o) => ({
      dueDate: o.due_date,
      pending: o.pending,
      original: o.amount,
      amount: o.amount,
    }))
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
    return false
  } finally {
    if (current === occurrenceRead) loading.value = false
  }
}

watch(
  () => props.open,
  (open) => {
    if (open) void load()
  },
  { immediate: true },
)

useServerRefresh(
  () => load(true),
  'database',
  () => !props.open || loading.value || saving.value || rows.value.some(isChanged),
)

function close() {
  emit('update:open', false)
}

function reset(row: DraftRow) {
  row.amount = seriesAmount.value
}

async function save() {
  error.value = null
  if (rows.value.some(isInvalid)) {
    error.value = 'Each amount must be positive, with at most two decimal places.'
    return
  }
  const edits: OccurrenceAmountEdit[] = rows.value.filter(isChanged).map((row) => ({
    due_date: row.dueDate,
    amount: isOverridden(row) ? String(row.amount).trim() : null,
  }))
  if (edits.length === 0) {
    close()
    return
  }
  saving.value = true
  try {
    await setOccurrenceAmounts(props.row.id, edits)
    emit('saved')
    close()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <Teleport to="body">
    <div
      v-if="props.open"
      class="mn-overlay"
      data-test="occurrences-dialog"
      @mousedown.self="close"
    >
      <form
        class="mn-dialog occurrences-dialog"
        data-test="occurrences-form"
        @submit.prevent="save"
      >
        <header class="mn-dialog-header">
          <h2 class="mn-section-title mn-section-title--flush">
            Edit individual occurrences
          </h2>
          <button
            type="button"
            class="mn-dialog-close"
            aria-label="Close"
            data-test="occurrences-close"
            @click="close"
          >
            &times;
          </button>
        </header>

        <dl class="summary" data-test="occurrences-summary">
          <div>
            <dt>{{ payeeLabel }}</dt>
            <dd data-test="summary-payee">{{ row.payee }}</dd>
          </div>
          <div>
            <dt>{{ accountLabel }}</dt>
            <dd data-test="summary-account">{{ row.account_name ?? '—' }}</dd>
          </div>
          <div>
            <dt>Amount</dt>
            <dd data-test="summary-amount">
              {{ formatMoney(parseAmount(seriesAmount || row.amount)) }}
            </dd>
          </div>
          <div>
            <dt>Label</dt>
            <dd class="summary-label" data-test="summary-label">
              <LabelPill
                v-if="row.label"
                :name="row.label.name"
                :color="row.label.color"
              />
              <span v-else>—</span>
            </dd>
          </div>
          <div>
            <dt>Next payment date</dt>
            <dd data-test="summary-next-date">{{ row.next_date }}</dd>
          </div>
          <div>
            <dt>Frequency</dt>
            <dd data-test="summary-frequency">{{ row.frequency_label }}</dd>
          </div>
        </dl>

        <div v-if="error" class="error" data-test="occurrences-error">{{ error }}</div>
        <p v-if="loading" class="muted" data-test="occurrences-loading">Loading…</p>
        <p
          v-else-if="rows.length === 0 && !error"
          class="muted"
          data-test="occurrences-empty"
        >
          This series has no upcoming occurrences.
        </p>

        <div v-else class="table-wrap">
          <table class="occurrences" data-test="occurrences-table">
            <thead>
              <tr>
                <th scope="col">Date</th>
                <th scope="col" class="amount-head">Amount</th>
                <th scope="col"><span class="sr-only">Override</span></th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="(occ, idx) in rows"
                :key="occ.dueDate"
                :class="{ 'row--alt': idx % 2 === 1, overridden: isOverridden(occ) }"
                data-test="occurrence-row"
              >
                <td class="date" data-test="occurrence-date">
                  {{ occ.dueDate }}
                  <span v-if="occ.pending" class="next-badge">next</span>
                </td>
                <td class="amount">
                  <input
                    v-model="occ.amount"
                    type="number"
                    step="0.01"
                    min="0.01"
                    :aria-label="`Amount on ${occ.dueDate}`"
                    :aria-invalid="isInvalid(occ)"
                    :data-test="`occurrence-amount-${occ.dueDate}`"
                  />
                </td>
                <td class="marker">
                  <template v-if="isOverridden(occ)">
                    <span class="override-badge" data-test="overridden"
                      >Overridden</span
                    >
                    <button
                      type="button"
                      class="mn-btn mn-btn--sm mn-btn--ghost"
                      :aria-label="`Reset ${occ.dueDate} to the series amount`"
                      :data-test="`reset-${occ.dueDate}`"
                      @click="reset(occ)"
                    >
                      <RotateCcw :size="12" aria-hidden="true" /> Reset
                    </button>
                  </template>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <footer class="mn-dialog-actions">
          <button
            type="button"
            class="mn-btn"
            data-test="occurrences-cancel"
            @click="close"
          >
            Cancel
          </button>
          <button
            type="submit"
            class="mn-btn mn-btn--primary"
            data-test="occurrences-save"
            :disabled="saving || loading"
          >
            {{ saving ? 'Saving…' : 'Save' }}
          </button>
        </footer>
      </form>
    </div>
  </Teleport>
</template>

<style scoped>
.occurrences-dialog {
  max-width: 520px;
  width: 100%;
  display: flex;
  flex-direction: column;
  max-height: 90vh;
}
.summary {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 16px;
  margin: 0 0 12px;
  padding: 10px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
}
.summary dt {
  font-size: 11px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  color: var(--color-text-muted);
}
.summary dd {
  margin: 2px 0 0;
  font-size: 13px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.summary-label {
  display: flex;
}
.table-wrap {
  flex: 1;
  min-height: 0;
  overflow: auto;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
}
.occurrences {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.occurrences thead th {
  position: sticky;
  top: 0;
  background: var(--color-surface);
  text-align: left;
  font-size: 11px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  color: var(--color-text-muted);
  padding: 6px 10px;
  border-bottom: 1px solid var(--color-border);
}
.occurrences td {
  padding: 3px 10px;
}
.row--alt {
  background: var(--color-row-alt);
}
.date {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.next-badge {
  margin-left: 6px;
  font-size: 11px;
  font-weight: 600;
  color: var(--color-primary);
}
.amount-head {
  width: 140px;
}
.amount input {
  width: 120px;
  padding: 4px 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-bg);
  color: var(--color-text);
  font-variant-numeric: tabular-nums;
  text-align: right;
}
.amount input[aria-invalid='true'] {
  border-color: var(--color-danger);
}
.overridden .amount input {
  border-color: var(--color-primary);
  font-weight: 600;
}
.marker {
  white-space: nowrap;
  display: flex;
  align-items: center;
  gap: 6px;
}
.override-badge {
  font-size: 11px;
  font-weight: 600;
  color: var(--color-primary);
}
.muted {
  color: var(--color-text-muted);
  font-size: 13px;
}
.error {
  color: var(--color-danger);
  font-size: 13px;
  margin-bottom: 10px;
}
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
  white-space: nowrap;
}
</style>
