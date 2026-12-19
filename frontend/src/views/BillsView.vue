<script setup lang="ts">
import {
  ArrowDown,
  ArrowUp,
  CornerDownLeft,
  Pencil,
  Plus,
  Receipt,
  SkipForward,
  Trash2,
} from '@lucide/vue'
import { computed, onMounted, ref } from 'vue'
import { storeToRefs } from 'pinia'

import { useIdentityStore } from '@/stores/identity'
import { useRecurringStore } from '@/stores/recurring'
import RecurringFormDialog from '@/components/RecurringFormDialog.vue'
import EditChoiceDialog from '@/components/EditChoiceDialog.vue'
import type { EditChoice } from '@/components/EditChoiceDialog.vue'
import OccurrencesDialog from '@/components/OccurrencesDialog.vue'
import EnterInLedgerDialog from '@/components/EnterInLedgerDialog.vue'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import SkipDialog from '@/components/SkipDialog.vue'
import type { RecurringGridRow, RecurringKind } from '@/api/types'
import type { RecurringSkipMode } from '@/api/recurring'
import { useAccountsStore } from '@/stores/accounts'
import { SKIP_TOOLTIP } from '@/utils/workflowHelp'
import { formatMoney, parseAmount } from '@/utils/money'
import { useServerRefresh } from '@/stores/dataSync'
import TitleBarActions from '@/components/TitleBarActions.vue'
import WorkflowHelp from '@/components/WorkflowHelp.vue'
import LabelPill from '@/components/LabelPill.vue'
import SetLabelDialog from '@/components/SetLabelDialog.vue'
import { useLabelsStore } from '@/stores/labels'
import GridCells from '@/components/grid/GridCells'
import GridFrame from '@/components/grid/GridFrame.vue'
import GridHeaderCells from '@/components/grid/GridHeaderCells.vue'
import { useGridColumns } from '@/components/grid/useGridColumns'
import type { GridColumnDef } from '@/utils/gridColumns'

const store = useRecurringStore()
const accountsStore = useAccountsStore()
const labelsStore = useLabelsStore()
// Scheduled bills and deposits are exactly what ReadOnly may not change, so the
// whole Actions column and the new-series buttons are gated (#0188). Hiding the
// column rather than greying four buttons per row keeps the grid legible; the
// track list drops with it so no empty 260px gap is left behind.
const identity = useIdentityStore()
const { items } = storeToRefs(store)
const error = ref<string | null>(null)

const dialogOpen = ref(false)
const dialogKind = ref<RecurringKind | 'transfer'>('bill')
const editTarget = ref<RecurringGridRow | null>(null)

/**
 * The grid's columns (#0436). The Actions column fits all four row actions
 * (Edit, Skip, Enter, Delete) on one line; when the window is too narrow the
 * grid scrolls sideways to it rather than clipping it. It may be moved but
 * never hidden (#0439), and exists only when the viewer may write — a
 * read-only viewer has no row actions.
 */
const DATA_COLUMNS: GridColumnDef[] = [
  { id: 'payee', label: 'Payee', width: 180, minWidth: 100, flex: 2 },
  { id: 'type', label: 'Type', width: 110, minWidth: 60 },
  { id: 'label', label: 'Label', width: 140, minWidth: 60, flex: 1 },
  { id: 'amount', label: 'Amount', width: 110, minWidth: 70 },
  { id: 'frequency', label: 'Frequency', width: 120, minWidth: 70, flex: 1 },
  { id: 'due_date', label: 'Due Date', width: 64, minWidth: 64, flex: 1 },
  { id: 'last_posted', label: 'Last paid', width: 64, minWidth: 64, flex: 1 },
  { id: 'account', label: 'Account', width: 64, minWidth: 60, flex: 1 },
  { id: 'memo', label: 'Memo', width: 100, minWidth: 60, flex: 1 },
]
const ACTIONS_COLUMN: GridColumnDef = {
  id: 'actions',
  label: 'Actions',
  width: 260,
  minWidth: 260,
  alwaysShown: true,
}
const grid = useGridColumns(
  'bills',
  () => (identity.canWrite ? [...DATA_COLUMNS, ACTIONS_COLUMN] : DATA_COLUMNS),
  { gap: 0, padding: 0 },
)
const gridColumns = grid.columns
const gridRowStyle = grid.rowStyle

const chooseTarget = ref<RecurringGridRow | null>(null)
const occurrencesTarget = ref<RecurringGridRow | null>(null)
const deleteTarget = ref<RecurringGridRow | null>(null)
const skipTarget = ref<RecurringGridRow | null>(null)
const enterTarget = ref<RecurringGridRow | null>(null)
const labelTarget = ref<RecurringGridRow | null>(null)
const savingLabel = ref(false)

async function openLabel(row: RecurringGridRow) {
  if (!identity.canWrite) return
  error.value = null
  try {
    await labelsStore.load()
    if (identity.canWrite) labelTarget.value = row
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}

async function confirmLabelChange(labelId: number | null) {
  if (!identity.canWrite || !labelTarget.value || savingLabel.value) return
  savingLabel.value = true
  error.value = null
  try {
    await store.update(labelTarget.value.id, { label_id: labelId })
    labelTarget.value = null
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    savingLabel.value = false
  }
}

// ---- row selection ---------------------------------------------------------
// The grid gets a selectable row so it can share the ledger's selected-row
// treatment. Selection identifies which row the primary actions would affect.
// Action buttons stop propagation, so only clicking the row body selects it.
const selectedId = ref<number | null>(null)

function selectRow(row: RecurringGridRow) {
  selectedId.value = row.id === selectedId.value ? null : row.id
}

// Double-clicking the row body is the Edit action. The two clicks before it
// toggled the selection on and off, so it is set again here. A double-click
// on one of the row's own buttons belongs to that button.
function onRowDblClick(row: RecurringGridRow, event: MouseEvent) {
  if (!identity.canWrite) return
  if (event.target instanceof Element && event.target.closest('button')) return
  selectedId.value = row.id
  openEdit(row)
}

// ---- sorting ---------------------------------------------------------------
// The grid's default order is Due Date ASC (soonest due first). Clicking a
// column header sorts by that column both ways; Actions is never sortable.
type SortKey =
  | 'type'
  | 'payee'
  | 'amount'
  | 'frequency'
  | 'due_date'
  | 'last_posted'
  | 'account'
  | 'memo'
// Every column but Label and Actions sorts; its column id is its SortKey.
const SORTABLE = new Set<string>([
  'payee',
  'type',
  'amount',
  'frequency',
  'due_date',
  'last_posted',
  'account',
  'memo',
])
const sortKey = ref<SortKey>('due_date')
const sortDir = ref<'asc' | 'desc'>('asc')

const activeSort = computed(() => sortKey.value)

const sorters: Record<SortKey, (r: RecurringGridRow) => string | number> = {
  payee: (r) => r.payee,
  type: typeLabel,
  amount: (r) => parseAmount(nextAmount(r)),
  frequency: (r) => r.frequency_label,
  due_date: (r) => r.due_date ?? '',
  last_posted: (r) => r.last_posted ?? '',
  account: (r) => r.account_name ?? '',
  memo: (r) => r.memo ?? '',
}

function compareValues(a: string | number, b: string | number): number {
  if (typeof a === 'number' && typeof b === 'number') return a - b
  return String(a).localeCompare(String(b))
}

const sortedItems = computed(() => {
  const key = sortKey.value
  const factor = sortDir.value === 'asc' ? 1 : -1
  return [...items.value].sort(
    (a, b) => factor * compareValues(sorters[key](a), sorters[key](b)),
  )
})

function toggleSort(key: SortKey) {
  if (sortKey.value === key) {
    sortDir.value = sortDir.value === 'asc' ? 'desc' : 'asc'
  } else {
    sortKey.value = key
    sortDir.value = 'asc'
  }
}

// ---- row display -----------------------------------------------------------

// The Amount column shows the next payment: when that occurrence is
// overridden, its own amount rather than the series amount (#0321).
function typeLabel(row: RecurringGridRow): string {
  if (row.kind === 'deposit') return 'Deposit'
  return row.to_account_id != null
    ? 'Transfer'
    : row.budget_only
      ? 'Budget Only'
      : 'Bill'
}

function nextAmount(row: RecurringGridRow): string {
  return row.amount_overridden && row.scheduled_amount
    ? row.scheduled_amount
    : row.amount
}

function signed(row: RecurringGridRow, value: string): string {
  const sign = row.kind === 'deposit' ? '+' : '-'
  return `${sign}${formatMoney(parseAmount(value))}`
}

function signedAmount(row: RecurringGridRow): string {
  return signed(row, nextAmount(row))
}

function dueText(row: RecurringGridRow): string {
  if (!row.due_date) return '—'
  return !row.budget_only && row.overdue_days > 0
    ? `${row.due_date} (${row.overdue_days} days overdue)`
    : row.due_date
}

function isOverdue(row: RecurringGridRow): boolean {
  return !row.budget_only && row.overdue_days > 0
}

// ---- actions ---------------------------------------------------------------

function bankAccounts() {
  return accountsStore.accounts.filter((a) => a.kind !== 'credit')
}

useServerRefresh(() => store.load())

async function refresh() {
  await Promise.all([store.load(), accountsStore.load()])
}

onMounted(async () => {
  try {
    await refresh()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
})

function openCreate(kind: RecurringKind | 'transfer') {
  if (!identity.canWrite) return
  editTarget.value = null
  dialogKind.value = kind
  dialogOpen.value = true
}

// Edit first asks whether to change the series or individual occurrences (#0320).
function openEdit(row: RecurringGridRow) {
  if (!identity.canWrite) return
  chooseTarget.value = row
}

function onEditChoice(choice: EditChoice) {
  const row = chooseTarget.value
  chooseTarget.value = null
  if (!identity.canWrite || !row) return
  if (choice === 'occurrences') {
    occurrencesTarget.value = row
    return
  }
  editTarget.value = row
  dialogKind.value =
    choice === 'transfer' || row.to_account_id != null ? 'transfer' : row.kind
  dialogOpen.value = true
}

function openDelete(row: RecurringGridRow) {
  if (!identity.canWrite) return
  deleteTarget.value = row
}

async function confirmDelete() {
  if (!identity.canWrite || !deleteTarget.value) return
  await store.remove(deleteTarget.value.id)
  deleteTarget.value = null
}

function openSkip(row: RecurringGridRow) {
  if (!identity.canWrite) return
  skipTarget.value = row
}

function openEnter(row: RecurringGridRow) {
  if (!identity.canWrite || row.budget_only) return
  enterTarget.value = row
}

async function confirmSkip(mode: RecurringSkipMode) {
  if (!identity.canWrite || !skipTarget.value) return
  await store.skip(skipTarget.value.id, mode)
  skipTarget.value = null
}

async function onSaved() {
  await refresh()
}
</script>

<template>
  <section class="bills" data-test="bills-view">
    <header class="mn-title-bar">
      <h1 class="mn-page-title">
        <Receipt :size="18" aria-hidden="true" />
        Bills &amp; Deposits
      </h1>
      <WorkflowHelp topic="bills" />
      <TitleBarActions />
    </header>

    <div class="bills-body mn-page-body">
      <p v-if="error" class="error" data-test="bills-error">{{ error }}</p>

      <div v-else class="summary" data-test="bills-summary">
        <span>{{ items.length }} active series</span>
        <span class="muted">{{ bankAccounts().length }} bank account(s)</span>
      </div>

      <GridFrame v-if="items.length > 0" :grid="grid" class="bills-frame">
        <div class="grid" data-test="bills-grid">
          <div class="grid-head" data-test="grid-head" :style="gridRowStyle">
            <GridHeaderCells :grid="grid">
              <template v-for="col in gridColumns" :key="col.id" #[col.id]>
                <button
                  v-if="SORTABLE.has(col.id)"
                  type="button"
                  class="head-cell sort"
                  :data-test="`sort-${col.id}`"
                  @click="toggleSort(col.id as SortKey)"
                >
                  <span>{{ col.label }}</span>
                  <ArrowDown
                    v-if="activeSort === col.id && sortDir === 'desc'"
                    :size="13"
                    aria-hidden="true"
                  />
                  <ArrowUp
                    v-else-if="activeSort === col.id && sortDir === 'asc'"
                    :size="13"
                    aria-hidden="true"
                  />
                </button>
                <div v-else class="head-cell" :class="`${col.id}-head`">
                  {{ col.label }}
                </div>
              </template>
            </GridHeaderCells>
          </div>

          <div
            v-for="(row, idx) in sortedItems"
            :key="row.id"
            class="grid-row"
            :class="{
              'grid-row--alt': idx % 2 === 0,
              selected: row.id === selectedId,
            }"
            data-test="bills-row"
            :style="gridRowStyle"
            @click="selectRow(row)"
            @dblclick="onRowDblClick(row, $event)"
          >
            <GridCells :columns="gridColumns">
              <template #payee>
                <div class="cell payee">
                  <span class="payee-name" data-test="payee-name">
                    {{ row.payee }}
                  </span>
                  <span
                    v-if="row.kind === 'deposit'"
                    class="kind-badge"
                    data-test="receive-from"
                  >
                    Receive from
                  </span>
                </div>
              </template>
              <template #type>
                <div class="cell type" data-test="row-type">{{ typeLabel(row) }}</div>
              </template>
              <template #label>
                <div class="cell label" data-test="row-label">
                  <button
                    v-if="identity.canWrite"
                    type="button"
                    class="label-edit"
                    :aria-label="`Change label for ${row.payee}`"
                    :data-test="`edit-label-${row.id}`"
                    @click.stop="openLabel(row)"
                  >
                    <LabelPill
                      v-if="row.label"
                      :name="row.label.name"
                      :color="row.label.color"
                    />
                    <span v-else>No label</span>
                  </button>
                  <LabelPill
                    v-else-if="row.label"
                    :name="row.label.name"
                    :color="row.label.color"
                  />
                </div>
              </template>
              <template #amount>
                <div
                  class="cell amount"
                  :class="{ 'amount--overridden': row.amount_overridden }"
                  :data-test="`amount-${row.id}`"
                  :title="
                    row.amount_overridden
                      ? `Next payment overridden; series amount ${signed(row, row.amount)}`
                      : undefined
                  "
                >
                  {{ signedAmount(row) }}
                  <span
                    v-if="row.amount_overridden"
                    class="override-mark"
                    :data-test="`amount-overridden-${row.id}`"
                    >next</span
                  >
                </div>
              </template>
              <template #frequency>
                <div class="cell freq">{{ row.frequency_label }}</div>
              </template>
              <template #due_date>
                <div
                  class="cell due"
                  :class="{ overdue: isOverdue(row) }"
                  data-test="due"
                >
                  {{ dueText(row) }}
                </div>
              </template>
              <template #last_posted>
                <div class="cell last-paid">{{ row.last_posted ?? '—' }}</div>
              </template>
              <template #account>
                <div class="cell account">
                  {{ row.account_name ?? '—'
                  }}<template v-if="row.to_account_id != null">
                    →
                    {{
                      accountsStore.accounts.find((a) => a.id === row.to_account_id)
                        ?.name ?? 'Destination account'
                    }}</template
                  >
                </div>
              </template>
              <template #memo>
                <div
                  class="cell memo"
                  data-test="row-memo"
                  :title="row.memo ?? undefined"
                >
                  {{ row.memo ?? '' }}
                </div>
              </template>
              <template #actions>
                <div v-if="identity.canWrite" class="cell actions">
                  <button
                    type="button"
                    class="mn-btn mn-btn--sm mn-btn--ghost"
                    data-test="edit-row"
                    aria-label="Edit"
                    @click="openEdit(row)"
                  >
                    <Pencil :size="13" aria-hidden="true" /> Edit
                  </button>
                  <button
                    type="button"
                    class="mn-btn mn-btn--sm mn-btn--ghost"
                    data-test="skip-row"
                    aria-label="Skip occurrence"
                    :title="SKIP_TOOLTIP"
                    :aria-description="SKIP_TOOLTIP"
                    @click="openSkip(row)"
                  >
                    <SkipForward :size="13" aria-hidden="true" /> Skip
                  </button>
                  <button
                    v-if="!row.budget_only"
                    type="button"
                    class="mn-btn mn-btn--sm mn-btn--ghost"
                    data-test="enter-row"
                    aria-label="Enter in ledger"
                    @click="openEnter(row)"
                  >
                    <CornerDownLeft :size="13" aria-hidden="true" /> Enter
                  </button>
                  <button
                    type="button"
                    class="mn-btn mn-btn--sm mn-btn--ghost-danger"
                    data-test="delete-row"
                    aria-label="Delete series"
                    @click="openDelete(row)"
                  >
                    <Trash2 :size="13" aria-hidden="true" /> Delete
                  </button>
                </div>
              </template>
            </GridCells>
          </div>
        </div>
      </GridFrame>

      <div v-else-if="!error" class="empty" data-test="bills-empty">
        <Plus :size="16" aria-hidden="true" />
        <span>No scheduled bills or deposits yet.</span>
      </div>

      <footer v-if="identity.canWrite" class="footer-actions">
        <button
          class="mn-btn mn-btn--accent"
          data-test="new-bill"
          @click="openCreate('bill')"
        >
          <Plus :size="14" aria-hidden="true" /> New bill
        </button>
        <button
          class="mn-btn mn-btn--accent"
          data-test="new-deposit"
          @click="openCreate('deposit')"
        >
          <Plus :size="14" aria-hidden="true" /> New deposit
        </button>
        <button
          class="mn-btn mn-btn--accent"
          data-test="new-transfer"
          @click="openCreate('transfer')"
        >
          <Plus :size="14" aria-hidden="true" /> New transfer
        </button>
      </footer>
    </div>

    <SetLabelDialog
      v-if="identity.canWrite && labelTarget"
      :count="1"
      :current="labelTarget.label?.id ?? null"
      :saving="savingLabel"
      @confirm="confirmLabelChange"
      @cancel="labelTarget = null"
    />

    <RecurringFormDialog
      :open="dialogOpen"
      :kind="dialogKind"
      :existing="editTarget"
      @update:open="dialogOpen = $event"
      @saved="onSaved"
    />

    <EditChoiceDialog
      v-if="chooseTarget"
      :open="true"
      :row="chooseTarget"
      @update:open="chooseTarget = null"
      @choose="onEditChoice"
    />

    <OccurrencesDialog
      v-if="occurrencesTarget"
      :open="true"
      :row="occurrencesTarget"
      @update:open="occurrencesTarget = null"
      @saved="onSaved"
    />

    <SkipDialog
      v-if="skipTarget"
      :open="true"
      :row="skipTarget"
      @update:open="skipTarget = null"
      @skip="confirmSkip"
    />

    <EnterInLedgerDialog
      v-if="enterTarget"
      :open="true"
      :row="enterTarget"
      @update:open="enterTarget = null"
      @saved="onSaved"
    />

    <ConfirmDialog
      v-if="deleteTarget"
      :open="true"
      title="Delete this schedule?"
      :message="`'${deleteTarget.payee}' will be removed from the grid; its past activity stays in the ledger.`"
      confirm-label="Delete"
      @update:open="deleteTarget = null"
      @confirm="confirmDelete"
    />
  </section>
</template>

<style scoped>
.bills {
  padding: 0;
  height: 100%;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.bills-body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.summary {
  display: flex;
  gap: 16px;
  margin-bottom: 12px;
  font-size: 14px;
}
.muted {
  color: var(--color-text-muted);
}
.error {
  color: var(--color-danger);
}
.label-edit {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
}

.bills-frame {
  flex: 1;
  min-height: 0;
}
.grid {
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  /* Fills the remaining height in the flex column; the sortable header stays
     fixed (sticky) while the rows scroll beneath it — mirroring the ledger's
     sticky header. The footer-actions live outside this box, below. */
  flex: 1;
  min-height: 0;
  overflow: auto;
}
.grid-head,
.grid-row {
  display: grid;
  /* Column tracks are bound inline from the shared GRID_TRACKS constant so
     header and rows always share the same list. */
  align-items: center;
}
.grid-head {
  position: sticky;
  top: 0;
  z-index: 2;
  background: var(--color-surface);
  border-bottom: 1px solid var(--color-border);
}
.grid-row {
  border-bottom: 1px solid var(--color-border);
  min-height: 30px;
  cursor: pointer;
}
/* Zebra striping by RENDER index (alternate rows get the ledger's alt tint),
   matching the ledger's absolute-index parity. Stable under sorting and under
   the fixed header. The subtle tint sits behind the row content; any hover
   tint on child tools still stands out above it. */
.grid-row--alt {
  background: var(--color-row-alt);
}
/* Selected row: the shared faded-darker-blue treatment (declared AFTER the
   zebra rule so it wins at equal specificity over BOTH stripes — .grid-row
   binds at most one stripe and .selected never coexists with a different
   background, but order still guarantees selection reads on top). Plain text,
   money numerals and other default cells inherit the reversed light
   foreground; the overdue date and deposit kind-badge are recolored to a light
   tint so they stay legible on the blue. */
.grid-row.selected {
  background: var(--color-row-selected);
  color: var(--color-on-selected);
}
.grid-row.selected .due.overdue {
  color: #ffcfcb;
}
.grid-row.selected .kind-badge {
  color: var(--color-primary-tint);
}
/* Row action tools (Edit/Skip/Enter/Delete) carry their own muted/danger
   color, so they must be explicitly flipped to the light foreground on a
   selected row (including hover, since the tools' own :hover darkens it). */
.grid-row.selected .mn-btn--sm,
.grid-row.selected .mn-btn--sm:hover {
  color: var(--color-on-selected);
}
.grid-row:last-child {
  border-bottom: none;
}
.head-cell {
  font-size: 12px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  color: var(--color-text-muted);
  padding: 8px 12px;
}
/* The header button fills its cell, as it did when it was the grid item. */
.head-cell.sort {
  width: 100%;
  border: none;
  background: transparent;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  text-align: left;
}
.head-cell.sort:hover {
  color: var(--color-text);
}
.actions-head {
  text-align: left;
}
.cell {
  padding: 2px 12px;
  font-size: 10.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.payee {
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.payee-name {
  font-weight: 600;
}
.kind-badge {
  font-size: 11px;
  font-weight: 600;
  color: var(--color-primary);
  width: fit-content;
}
/* Label cell: the pill clips to the cell. */
.cell.label {
  display: flex;
  overflow: hidden;
}
.due {
  font-variant-numeric: tabular-nums;
}
.due.overdue {
  color: var(--color-danger);
  font-weight: 600;
}
.amount {
  font-variant-numeric: tabular-nums;
}
.amount--overridden {
  font-weight: 600;
}
.override-mark {
  margin-left: 4px;
  font-size: 10px;
  font-weight: 600;
  color: var(--color-primary);
}
.grid-row.selected .override-mark {
  color: var(--color-primary-tint);
}
.actions {
  display: flex;
  gap: 4px;
  align-items: center;
}
.footer-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 16px;
}
.empty {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 16px;
  color: var(--color-text-muted);
}
</style>
