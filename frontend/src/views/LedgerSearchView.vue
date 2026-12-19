<script setup lang="ts">
import { useDataSyncStore, useServerRefresh } from '@/stores/dataSync'
import TitleBarActions from '@/components/TitleBarActions.vue'
import { Search, X } from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

import {
  bulkSetSearchLabel,
  getSearchLabelSelection,
  searchLedger,
} from '@/api/ledgerSearch'
import { useAccountsStore } from '@/stores/accounts'
import { useLabelsStore } from '@/stores/labels'
import { useIdentityStore } from '@/stores/identity'
import { NO_LABEL_FILTER_VALUE, useLedgerSearchStore } from '@/stores/ledgerSearch'
import { formatMoney, parseAmount } from '@/utils/money'
import { resolveLedgerSearchDateRange } from '@/utils/ledgerSearchDateRange'
import {
  isNearTop,
  PROGRESSIVE_LOAD_THRESHOLD,
  preserveScrollAfterPrepend,
} from '@/utils/progressiveScroll'
import LabelPill from '@/components/LabelPill.vue'
import SetLabelDialog from '@/components/SetLabelDialog.vue'
import GridCells from '@/components/grid/GridCells'
import GridColumnChooser from '@/components/grid/GridColumnChooser.vue'
import GridHeaderCells from '@/components/grid/GridHeaderCells.vue'
import { useGridColumns } from '@/components/grid/useGridColumns'
import type { GridColumnDef } from '@/utils/gridColumns'

/**
 * Ledger search (feature #0069). Server-side search across one account or all,
 * with free text + structured filters. Matches are not contiguous in the full
 * ledger, so results deliberately show no running balance; the footer reports
 * total match count and sum over the whole filtered set.
 */

const accountsStore = useAccountsStore()
const labelsStore = useLabelsStore()
const searchStore = useLedgerSearchStore()
// Bulk labelling changes financial records, so the Set label action and its
// modal are absent for a read-only viewer (#0188). Searching, filtering,
// sorting, and selecting rows are all untouched.
const identity = useIdentityStore()
const accounts = computed(() => accountsStore.accounts)
const labels = computed(() => labelsStore.labels)

const PAGE_SIZE = 100

// The results' columns (#0436); header and rows share their tracks.
const COLUMNS: GridColumnDef[] = [
  { id: 'select', label: '', width: 24, minWidth: 24, fixed: 'start' },
  { id: 'date', label: 'Date', width: 90, minWidth: 72, flex: 1 },
  { id: 'account', label: 'Account', width: 110, minWidth: 60, flex: 1 },
  { id: 'type', label: 'Type', width: 90, minWidth: 56 },
  { id: 'payee', label: 'Payee / Memo', width: 200, minWidth: 80, flex: 2 },
  { id: 'label', label: 'Label', width: 120, minWidth: 56 },
  { id: 'amount', label: 'Amount', width: 100, minWidth: 64, align: 'end' },
]
const grid = useGridColumns('ledger-search', COLUMNS, { gap: 12, padding: 28 })
const { columns, rowStyle } = grid

const kindLabel: Record<string, string> = {
  manual: 'Manual',
  withdrawal: 'Withdrawal',
  deposit: 'Deposit',
  transfer: 'Transfer',
}

const filters = searchStore.filters
const entries = computed(() => searchStore.entries)
const totalMatches = computed(() => searchStore.totalMatches)
const totalSum = computed(() => searchStore.totalSum)
const prevCursor = computed(() => searchStore.prevCursor)
const loading = ref(false)
const loadingOlder = ref(false)
const error = ref<string | null>(null)
// Whether a search has been run at least once (so we can show "no results
// yet" vs "no matches").
const hasRun = computed(() => searchStore.hasRun)
const resultsList = ref<HTMLElement | null>(null)
const selectedIds = ref(new Set<number>())
const allSelected = ref(false)
const excludedIds = ref(new Set<number>())
const showLabelModal = ref(false)
// The selection's current label: undefined when its entries are mixed.
const currentLabelId = ref<number | null | undefined>(undefined)
const savingLabel = ref(false)
const labelDraftLoading = ref(false)

const selectedCount = computed(() =>
  allSelected.value
    ? totalMatches.value - excludedIds.value.size
    : selectedIds.value.size,
)
const headerChecked = computed(
  () => selectedCount.value > 0 && selectedCount.value === totalMatches.value,
)
const headerIndeterminate = computed(
  () => selectedCount.value > 0 && !headerChecked.value,
)

function isSelected(id: number): boolean {
  return allSelected.value ? !excludedIds.value.has(id) : selectedIds.value.has(id)
}
function toggleEntry(id: number): void {
  const target = allSelected.value ? excludedIds.value : selectedIds.value
  const next = new Set(target)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  if (allSelected.value) excludedIds.value = next
  else selectedIds.value = next
}
function toggleAll(): void {
  allSelected.value = !headerChecked.value
  selectedIds.value = new Set()
  excludedIds.value = new Set()
}
function resetSelection(): void {
  allSelected.value = false
  selectedIds.value = new Set()
  excludedIds.value = new Set()
}

const query = computed(() => {
  const dateRange = resolveLedgerSearchDateRange(filters.dateRange, new Date(), {
    dateFrom: filters.dateFrom,
    dateTo: filters.dateTo,
  })
  return {
    label_scope:
      filters.labelScope === ''
        ? undefined
        : filters.labelScope === 'unlabelled'
          ? ('unlabelled' as const)
          : Number(filters.labelScope),
    budget_direction: filters.budgetDirection || undefined,
    q: filters.q || undefined,
    account_id: filters.accountId === '' ? undefined : filters.accountId,
    date_from: dateRange.dateFrom,
    date_to: dateRange.dateTo,
    amount_min: filters.amountMin || undefined,
    amount_max: filters.amountMax || undefined,
    kind: filters.kind === '' ? undefined : filters.kind,
    label: filters.labelName || undefined,
    limit: PAGE_SIZE,
  }
})

function clearBudgetFilters() {
  filters.labelScope = ''
  filters.budgetDirection = ''
  void runSearch()
}

const sync = useDataSyncStore()
let searchRead = 0
let liveRead: Promise<boolean | void> | undefined
let olderRead: Promise<void> | undefined
async function runSearch(): Promise<void> {
  const request = ++searchRead
  const revision = sync.database
  const submitted = { ...query.value }
  loading.value = true
  error.value = null
  try {
    const page = await searchLedger(submitted)
    if (request !== searchRead) return
    searchStore.entries = page.entries
    searchStore.totalMatches = page.total_matches
    searchStore.totalSum = page.total_sum
    searchStore.prevCursor = page.prev_cursor
    searchStore.submittedQuery = submitted
    searchStore.hasRun = true
    searchStore.resultsRevision = revision
    resetSelection()
    await nextTick()
    if (resultsList.value) resultsList.value.scrollTop = resultsList.value.scrollHeight
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    if (request === searchRead) loading.value = false
  }
}

async function loadOlder(): Promise<void> {
  const request = searchRead
  while (liveRead) await liveRead.catch(() => undefined)
  if (request !== searchRead || loading.value || olderRead || !prevCursor.value) return
  const pending = loadOlderPage(prevCursor.value)
  olderRead = pending
  try {
    await pending
  } finally {
    olderRead = undefined
    loadingOlder.value = false
  }
}

async function loadOlderPage(cursor: string): Promise<void> {
  loadingOlder.value = true
  error.value = null
  const list = resultsList.value
  const previousScrollTop = list?.scrollTop ?? 0
  const previousScrollHeight = list?.scrollHeight ?? 0
  try {
    const request = searchRead
    const page = await searchLedger({
      ...searchStore.submittedQuery!,
      before: cursor,
    })
    if (request !== searchRead) return
    searchStore.entries = page.entries.concat(entries.value)
    searchStore.prevCursor = page.prev_cursor
    await nextTick()
    if (list) {
      preserveScrollAfterPrepend(list, previousScrollTop, previousScrollHeight)
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}

function onResultsScroll(): void {
  const list = resultsList.value
  if (!list || !isNearTop(list, PROGRESSIVE_LOAD_THRESHOLD)) return
  void loadOlder()
}

function clearFilters(): void {
  searchRead++
  loading.value = false
  searchStore.clear()
  resetSelection()
}

function initializeLabelDraftFromLoadedSelection(): void {
  const ids = entries.value
    .filter((entry) => isSelected(entry.id))
    .map((entry) => entry.label?.id ?? null)
  const uniform = ids.length > 0 && ids.every((id) => id === ids[0])
  currentLabelId.value = uniform ? ids[0] : undefined
}

async function openLabelModal(): Promise<void> {
  if (!identity.canWrite) return
  // Always reset the draft before deriving it. This prevents a cancelled or
  // previously confirmed dialog from leaking choices into a new selection.
  currentLabelId.value = undefined
  showLabelModal.value = true
  labelDraftLoading.value = true
  try {
    if (!allSelected.value) {
      initializeLabelDraftFromLoadedSelection()
      return
    }
    const summary = await getSearchLabelSelection({
      ...(searchStore.submittedQuery ?? {}),
      select_all: true,
      excluded_entry_ids: [...excludedIds.value],
    })
    currentLabelId.value = summary.uniform ? summary.label_id : undefined
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    labelDraftLoading.value = false
  }
}

async function refreshResults() {
  const pending = readRefreshedResults(olderRead)
  liveRead = pending
  try {
    return await pending
  } finally {
    if (liveRead === pending) liveRead = undefined
  }
}

async function readRefreshedResults(paging: Promise<void> | undefined) {
  const beforePaging = searchRead
  if (paging) await paging
  if (beforePaging !== searchRead) return false
  const submitted = searchStore.submittedQuery
  if (!submitted) return
  const request = ++searchRead
  const revision = sync.database
  const desiredCount = entries.value.length
  let page = await searchLedger({
    ...submitted,
    limit: Math.min(Math.max(desiredCount, PAGE_SIZE), 200),
  })
  const { total_matches, total_sum } = page
  const refreshed = [...page.entries]
  while (
    page.prev_cursor &&
    refreshed.length < desiredCount &&
    request === searchRead
  ) {
    page = await searchLedger({
      ...submitted,
      before: page.prev_cursor,
      limit: Math.min(desiredCount - refreshed.length, 200),
    })
    refreshed.unshift(...page.entries)
  }
  if (request !== searchRead) return false
  searchStore.totalMatches = total_matches
  searchStore.totalSum = total_sum
  searchStore.entries = refreshed
  searchStore.resultsRevision = revision
  searchStore.prevCursor = page.prev_cursor
}

useServerRefresh(
  refreshResults,
  'database',
  () =>
    loading.value || loadingOlder.value || showLabelModal.value || savingLabel.value,
)

async function confirmLabelChange(labelId: number | null): Promise<void> {
  if (!identity.canWrite) return
  savingLabel.value = true
  error.value = null
  try {
    const selection = allSelected.value
      ? {
          ...searchStore.submittedQuery,
          select_all: true,
          excluded_entry_ids: [...excludedIds.value],
        }
      : { entry_ids: [...selectedIds.value] }
    await bulkSetSearchLabel({ ...selection, label_id: labelId })
    await refreshResults()
    showLabelModal.value = false
    resetSelection()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    savingLabel.value = false
  }
}

onMounted(async () => {
  try {
    await accountsStore.load()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
  try {
    await labelsStore.load()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
  // Another page set these filters and expects their results (#0195). Consume
  // the request before running so a failed search is not retried on every
  // return, and run instead of restoring scroll: there is nothing to restore.
  if (searchStore.pendingRun) {
    searchStore.pendingRun = false
    await runSearch()
    return
  }
  if (searchStore.resultsRevision !== sync.database && !loading.value)
    await refreshResults().catch(() => undefined)
  await nextTick()
  if (resultsList.value) resultsList.value.scrollTop = searchStore.scrollTop
})

onBeforeUnmount(() => {
  searchRead++
  searchStore.scrollTop = resultsList.value?.scrollTop ?? 0
})
</script>

<template>
  <section class="search-view" data-test="search-view">
    <header class="mn-title-bar">
      <h1 class="mn-page-title">
        <Search :size="18" aria-hidden="true" />
        Search Ledger
      </h1>
      <TitleBarActions />
    </header>

    <div class="search-content mn-page-body">
      <p v-if="error" class="error" data-test="search-error">{{ error }}</p>

      <p
        v-if="filters.budgetDirection || filters.labelScope"
        data-test="budget-search-scope"
      >
        Budget {{ filters.budgetDirection }} ·
        {{
          filters.labelScope === 'unlabelled'
            ? 'Unclassified'
            : labels.find((t) => String(t.id) === filters.labelScope)?.name ||
              'Selected label'
        }}
        · transfers excluded.
        <button type="button" class="mn-btn mn-btn--sm" @click="clearBudgetFilters">
          Clear Budget filters
        </button>
      </p>
      <form class="search-bar" data-test="search-bar" @submit.prevent="runSearch">
        <label class="field search-q-field">
          <span>Payee / memo</span>
          <input
            v-model="filters.q"
            class="mn-input search-q"
            type="search"
            aria-label="Search payee or memo"
            data-test="search-q"
          />
        </label>

        <label class="field">
          <span>Account</span>
          <select
            v-model="filters.accountId"
            class="mn-input"
            data-test="filter-account"
          >
            <option value="">All accounts</option>
            <option v-for="a in accounts" :key="a.id" :value="a.id">
              {{ a.name }}
            </option>
          </select>
        </label>

        <label class="field">
          <span>Date range</span>
          <select
            v-model="filters.dateRange"
            class="mn-input"
            data-test="filter-date-range"
          >
            <option value="7_days">7 days</option>
            <option value="30_days">30 days</option>
            <option value="60_days">60 days</option>
            <option value="90_days">90 days</option>
            <option value="year_to_date">Year to date</option>
            <option value="one_year">One year</option>
            <option value="all_time">All time</option>
            <option value="custom">Custom</option>
          </select>
        </label>

        <template v-if="filters.dateRange === 'custom'">
          <label class="field">
            <span>From</span>
            <input
              v-model="filters.dateFrom"
              class="mn-input"
              type="date"
              data-test="filter-from"
            />
          </label>

          <label class="field">
            <span>To</span>
            <input
              v-model="filters.dateTo"
              class="mn-input"
              type="date"
              data-test="filter-to"
            />
          </label>
        </template>

        <label class="field">
          <span>Amount min</span>
          <input
            v-model="filters.amountMin"
            class="mn-input"
            type="text"
            inputmode="decimal"
            data-test="filter-amount-min"
          />
        </label>

        <label class="field">
          <span>Amount max</span>
          <input
            v-model="filters.amountMax"
            class="mn-input"
            type="text"
            inputmode="decimal"
            data-test="filter-amount-max"
          />
        </label>

        <label class="field">
          <span>Type</span>
          <select v-model="filters.kind" class="mn-input" data-test="filter-kind">
            <option value="">Any</option>
            <option value="manual">Manual</option>
            <option value="withdrawal">Withdrawal</option>
            <option value="deposit">Deposit</option>
            <option value="transfer">Transfer</option>
          </select>
        </label>

        <label class="field">
          <span>Label</span>
          <select v-model="filters.labelName" class="mn-input" data-test="filter-label">
            <option value="">Any</option>
            <option :value="NO_LABEL_FILTER_VALUE">[No Label]</option>
            <option v-for="l in labels" :key="l.id" :value="l.name">
              {{ l.name }}
            </option>
          </select>
        </label>

        <div class="bar-actions">
          <button
            type="submit"
            class="mn-btn mn-btn--primary"
            data-test="search-submit"
          >
            <Search :size="14" aria-hidden="true" /> Search
          </button>
          <button
            type="button"
            class="mn-btn mn-btn--ghost"
            data-test="search-clear"
            @click="clearFilters"
          >
            <X :size="14" aria-hidden="true" /> Clear
          </button>
        </div>
      </form>

      <div class="results" data-test="results">
        <template v-if="loading && entries.length === 0">
          <div class="placeholder">Searching…</div>
        </template>

        <template v-else-if="hasRun && entries.length === 0">
          <div class="placeholder">No transactions match your search.</div>
        </template>

        <template v-else>
          <div
            v-if="loadingOlder"
            class="results-loading"
            aria-live="polite"
            data-test="search-loading-older"
          >
            Loading older matches…
          </div>
          <div ref="resultsList" class="results-list" @scroll="onResultsScroll">
            <div class="results-header" :style="rowStyle">
              <GridHeaderCells :grid="grid" tag="span">
                <template #select>
                  <input
                    type="checkbox"
                    aria-label="Select all matching transactions"
                    data-test="select-all"
                    :checked="headerChecked"
                    :indeterminate="headerIndeterminate"
                    @change="toggleAll"
                  />
                </template>
                <template #amount><span class="num">Amount</span></template>
              </GridHeaderCells>
            </div>
            <ul class="results-rows">
              <li
                v-for="entry in entries"
                :key="entry.id"
                class="result-row"
                :data-test="`search-row-${entry.id}`"
                :style="rowStyle"
              >
                <GridCells :columns="columns">
                  <template #select>
                    <input
                      type="checkbox"
                      :aria-label="`Select ${entry.payee}`"
                      :checked="isSelected(entry.id)"
                      @change="toggleEntry(entry.id)"
                    />
                  </template>
                  <template #date>
                    <span class="date">{{ entry.date }}</span>
                  </template>
                  <template #account>
                    <span class="account">{{ entry.account_name ?? '—' }}</span>
                  </template>
                  <template #type>
                    <span class="type">{{ kindLabel[entry.kind ?? 'manual'] }}</span>
                  </template>
                  <template #payee>
                    <span class="payee">
                      {{ entry.payee }}
                      <span v-if="entry.memo" class="memo">{{ entry.memo }}</span>
                    </span>
                  </template>
                  <template #label>
                    <span class="label-cell" data-test="search-entry-label">
                      <LabelPill
                        v-if="entry.label"
                        :name="entry.label.name"
                        :color="entry.label.color"
                      />
                    </span>
                  </template>
                  <template #amount>
                    <span class="num">{{
                      formatMoney(parseAmount(entry.amount))
                    }}</span>
                  </template>
                </GridCells>
              </li>
            </ul>
          </div>
          <GridColumnChooser :grid="grid" />

          <footer class="results-footer" data-test="search-summary">
            <div v-if="selectedCount" class="selection-actions">
              <button
                v-if="identity.canWrite"
                type="button"
                class="mn-btn mn-btn--primary"
                data-test="set-label"
                @click="openLabelModal"
              >
                Set label
              </button>
              <span data-test="selected-count">
                {{ selectedCount }} selected{{ allSelected ? ' (all matches)' : '' }}
              </span>
            </div>
            <span>{{ totalMatches }} match{{ totalMatches === 1 ? '' : 'es' }}</span>
            <span class="sum">Sum: {{ formatMoney(parseAmount(totalSum)) }}</span>
          </footer>
        </template>
      </div>
    </div>

    <SetLabelDialog
      v-if="identity.canWrite && showLabelModal"
      :count="selectedCount"
      :current="currentLabelId"
      :loading="labelDraftLoading"
      :saving="savingLabel"
      @confirm="confirmLabelChange"
      @cancel="showLabelModal = false"
    />
  </section>
</template>

<style scoped>
.search-view {
  display: flex;
  flex-direction: column;
  height: 100%;
  box-sizing: border-box;
  overflow: hidden;
}
.search-content {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
  overflow: hidden;
}
.error {
  color: var(--color-danger);
}
.search-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: flex-end;
  padding: 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
}
.search-q {
  width: 100%;
  box-sizing: border-box;
}
.search-q-field {
  flex: 1 1 220px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--color-text-muted);
}
.bar-actions {
  display: flex;
  gap: 8px;
  align-items: flex-end;
}
.search-bar .mn-btn {
  line-height: 1.5;
  padding-block: 4px;
}
.results {
  position: relative;
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  overflow: hidden;
}
.results-header,
.result-row {
  display: grid;
  /* Tracks and minimum width bound inline from the shared column model. */
  gap: 12px;
  align-items: center;
  padding: 7px 14px;
}
.results-header {
  position: sticky;
  top: 0;
  z-index: 1;
  background: var(--color-surface);
  color: var(--color-text-muted);
  font-size: 12px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  border-bottom: 1px solid var(--color-border);
}
/* One scroll frame for the header and rows, so they move sideways together
   when the columns are wider than the frame (#0436). */
.results-list {
  flex: 1;
  min-height: 0;
  overflow: auto;
  /* Older matches are prepended; the explicit height-delta compensation in
     loadOlder is the sole scroll-anchor adjustment. */
  overflow-anchor: none;
}
.results-rows {
  list-style: none;
  margin: 0;
  padding: 0;
}
.results-loading {
  position: absolute;
  top: 34px;
  right: 0;
  left: 0;
  z-index: 1;
  padding: 6px 14px;
  background: rgb(255 255 255 / 85%);
  color: var(--color-text-muted);
  font-size: 12px;
  text-align: center;
  pointer-events: none;
}
.result-row {
  border-bottom: 1px solid var(--color-border);
  font-size: 12.5px;
}
.result-row:nth-child(odd) {
  background: var(--color-row-alt);
}
.payee {
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.memo {
  display: block;
  color: var(--color-text-muted);
  font-size: 11.5px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.label-cell {
  display: inline-flex;
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  white-space: nowrap;
}
.type {
  color: var(--color-text-muted);
  font-size: 12px;
}
.num {
  font-family: var(--font-mono);
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.placeholder {
  padding: 24px;
  text-align: center;
  color: var(--color-text-muted);
}
.load-more {
  margin: 12px auto;
  display: block;
}
.results-footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 16px;
  padding: 10px 14px;
  border-top: 1px solid var(--color-border);
  background: var(--color-surface);
  font-size: 12px;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  color: var(--color-text-muted);
}
.results-footer .sum {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  font-size: 16px;
  font-weight: 700;
  color: var(--color-text);
}
.selection-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-right: auto;
}
</style>
