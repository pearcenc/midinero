<script setup lang="ts">
import { Landmark } from '@lucide/vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  acceptManualMatch,
  acceptReconciliation,
  createLedgerEntry,
  deleteLedgerEntry,
  fetchLedger,
  unmatchManualMatch,
  unmatchReconciliation,
  updateLedgerEntry,
} from '@/api/ledger'
import type { LedgerEntryDraft, LedgerMutation } from '@/api/ledger'
import { bulkSetSearchLabel } from '@/api/ledgerSearch'
import { useAccountsStore } from '@/stores/accounts'
import { useServerRefresh } from '@/stores/dataSync'
import { useIdentityStore } from '@/stores/identity'
import { useLabelsStore } from '@/stores/labels'
import type { Account, LedgerEntry } from '@/api/types'
import HelocSummary from '@/components/HelocSummary.vue'
import LedgerEditorPanel from '@/components/LedgerEditorPanel.vue'
import LedgerVirtualScroll from '@/components/LedgerVirtualScroll.vue'
import ReconciliationDialog from '@/components/ReconciliationDialog.vue'
import SetLabelDialog from '@/components/SetLabelDialog.vue'
import TitleBarActions from '@/components/TitleBarActions.vue'

const props = defineProps<{ id: string }>()

const accountId = () => Number(props.id)

const store = useAccountsStore()
// The account row comes from the shared store, so renames/balance changes made
// anywhere else (and refreshed via store.load()) show up here automatically.
const account = computed<Account | null>(() => store.byId(accountId()) ?? null)
// Ledger entries, their labels, and reconciliation are financial records: every
// path that changes one is gated on `canWrite` (#0188). The handlers re-check
// it so a keyboard or programmatic activation cannot reach a hidden control's
// write.
const identity = useIdentityStore()
const labelsStore = useLabelsStore()

const entries = ref<LedgerEntry[]>([])
// Simple forward paging: the ledger opens with the most recent PAGE_SIZE rows
// and only ever loads OLDER rows as the user scrolls up, prepending them. It
// never unloads rows — the newest tail stays in memory the whole time, so
// there is no need to page toward newer entries.
const prevCursor = ref<string | null>(null)
const loading = ref(false)
const loadingOlder = ref(false)
const error = ref<string | null>(null)
const selectedIds = ref(new Set<number>())
const showLabelModal = ref(false)
const labelEntry = ref<LedgerEntry | null>(null)
// The selection's current label: undefined when its entries are mixed.
const currentLabelId = ref<number | null | undefined>(undefined)
const savingLabel = ref(false)

const selectedEntry = ref<LedgerEntry | null>(null)
// Bumped to ask the virtual scroll to show the newest entries after the first
// page of an account is loaded (on mount and on account switch).
const scrollKey = ref(0)

// Page size: the initial load fetches the most recent PAGE_SIZE rows, and each
// scroll-up fetch prepends another PAGE_SIZE older rows.
const PAGE_SIZE = 100

// Phase 6 reconciliation dialog state (one row at a time).
const reconcileOpen = ref(false)
const reconcileEntry = ref<LedgerEntry | null>(null)

// Load the most recent page and snap to the bottom (edits, account switches,
// initial open). Never walks the whole history.
let ledgerRead = 0
let liveRead: Promise<boolean | void> | undefined
const saving = ref(0)
async function loadTail(options: { minLoadingMs?: number } = {}) {
  const { minLoadingMs = 0 } = options
  const id = accountId()
  const request = ++ledgerRead
  loading.value = true
  error.value = null
  const started = performance.now()
  try {
    // Refresh the account row (name/current_balance) from the shared store so
    // this ledger reflects any server-side drift before rendering.
    await store.load()
    // No cursor -> the server returns the most recent PAGE_SIZE rows.
    if (request !== ledgerRead) return
    const page = await fetchLedger(id, { limit: PAGE_SIZE })
    if (request !== ledgerRead) return
    entries.value = page.entries
    selectedIds.value = new Set()
    prevCursor.value = page.prev_cursor
    scrollKey.value = scrollKey.value + 1
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    // On account switches the new page's fetch can resolve in well under one
    // animation frame, so the loading overlay would never be painted (the
    // loading=true render is committed and immediately overwritten by
    // loading=false). Holding the overlay for a short minimum makes the switch
    // visibly "loading" instead of a silent jump. (Initial load and in-place
    // refreshes already render long enough, so they pass the default 0.)
    const elapsed = performance.now() - started
    if (elapsed < minLoadingMs) {
      await new Promise((r) => setTimeout(r, minLoadingMs - elapsed))
    }
    if (request === ledgerRead) loading.value = false
  }
}

async function refreshLedger() {
  const pending = refreshRows()
  liveRead = pending
  try {
    return await pending
  } finally {
    if (liveRead === pending) liveRead = undefined
  }
}

async function refreshRows() {
  const request = ++ledgerRead
  const id = accountId()
  const desiredCount = Math.max(entries.value.length, PAGE_SIZE)
  let page = await fetchLedger(id, { limit: Math.min(desiredCount, 200) })
  const refreshed = [...page.entries]
  while (
    page.prev_cursor &&
    refreshed.length < desiredCount &&
    request === ledgerRead
  ) {
    page = await fetchLedger(id, {
      before: page.prev_cursor,
      limit: Math.min(desiredCount - refreshed.length, 200),
    })
    refreshed.unshift(...page.entries)
  }
  if (request !== ledgerRead) return false
  entries.value = refreshed
  prevCursor.value = page.prev_cursor
}

// Scroll up toward older rows -> fetch the batch strictly older than the
// current oldest row and prepend it. Rows are never removed, so the newest
// tail stays in memory; when prevCursor is null there is no older history left
// to fetch.
async function loadOlder() {
  const request = ledgerRead
  while (liveRead) await liveRead.catch(() => undefined)
  if (
    request !== ledgerRead ||
    loading.value ||
    loadingOlder.value ||
    !prevCursor.value
  )
    return
  loadingOlder.value = true
  error.value = null
  try {
    const page = await fetchLedger(accountId(), {
      before: prevCursor.value,
      limit: PAGE_SIZE,
    })
    if (request !== ledgerRead) return
    entries.value = page.entries.concat(entries.value)
    prevCursor.value = page.prev_cursor
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    loadingOlder.value = false
  }
}

function onSelect(entry: LedgerEntry) {
  selectedEntry.value = entry
}

function onNew() {
  selectedEntry.value = null
}

function toggleSelection(entryId: number): void {
  const next = new Set(selectedIds.value)
  if (next.has(entryId)) next.delete(entryId)
  else next.add(entryId)
  selectedIds.value = next
}

function openLabelModal(): void {
  if (!identity.canWrite) return
  labelEntry.value = null
  const ids = entries.value
    .filter((entry) => selectedIds.value.has(entry.id))
    .map((entry) => entry.label?.id ?? null)
  const uniform = ids.length > 0 && ids.every((id) => id === ids[0])
  currentLabelId.value = uniform ? ids[0] : undefined
  showLabelModal.value = true
}

function openEntryLabel(entry: LedgerEntry): void {
  if (!identity.canWrite) return
  labelEntry.value = entry
  currentLabelId.value = entry.label?.id ?? null
  showLabelModal.value = true
}

async function confirmLabelChange(labelId: number | null): Promise<void> {
  if (!identity.canWrite) return
  const singleEntry = labelEntry.value
  const ids = new Set(singleEntry ? [singleEntry.id] : selectedIds.value)
  savingLabel.value = true
  error.value = null
  saving.value++
  if (!loading.value) ledgerRead++
  try {
    await bulkSetSearchLabel({ entry_ids: [...ids], label_id: labelId })
    const label = labelsStore.labels.find((l) => l.id === labelId) ?? null
    entries.value = entries.value.map((entry) =>
      ids.has(entry.id) ? { ...entry, label, label_id: labelId } : entry,
    )
    if (selectedEntry.value && ids.has(selectedEntry.value.id)) {
      selectedEntry.value = { ...selectedEntry.value, label, label_id: labelId }
    }
    showLabelModal.value = false
    if (!singleEntry) selectedIds.value = new Set()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    saving.value--
    savingLabel.value = false
  }
}

async function onSubmit(payload: LedgerEntryDraft, edits: LedgerMutation) {
  if (!identity.canWrite) return
  saving.value++
  if (!loading.value) ledgerRead++
  try {
    if (selectedEntry.value == null) {
      await createLedgerEntry(accountId(), {
        ...payload,
        memo: payload.memo ?? null,
      })
    } else if (Object.keys(edits).length) {
      await updateLedgerEntry(accountId(), selectedEntry.value.id, edits)
    } else {
      selectedEntry.value = null
      return
    }
    selectedEntry.value = null
    await loadTail()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    saving.value--
  }
}

async function onDelete(entryId: number) {
  if (!identity.canWrite) return
  if (!window.confirm('Delete this transaction?')) return
  saving.value++
  if (!loading.value) ledgerRead++
  try {
    await deleteLedgerEntry(accountId(), entryId)
    selectedEntry.value = null
    await loadTail()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    saving.value--
  }
}

// ---- reconciliation (Phase 6) ------------------------------------------------

function openReconcile(entry: LedgerEntry) {
  if (!identity.canWrite) return
  reconcileEntry.value = entry
  reconcileOpen.value = true
}

async function onAccept(entry: LedgerEntry) {
  if (!identity.canWrite) return
  error.value = null
  saving.value++
  if (!loading.value) ledgerRead++
  try {
    await acceptReconciliation(accountId(), entry.id)
    await loadTail()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    saving.value--
  }
}

async function onUnmatch(entry: LedgerEntry) {
  if (!identity.canWrite || !entry.reconciliation) return
  const { series_payee, due_date } = entry.reconciliation
  if (
    !window.confirm(
      `Unmatch from ${series_payee} due ${due_date}? It goes back to unpaid.`,
    )
  )
    return
  error.value = null
  saving.value++
  if (!loading.value) ledgerRead++
  try {
    await unmatchReconciliation(accountId(), entry.id)
    await loadTail()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    saving.value--
  }
}

// ---- manual-entry reconciliation (issue #0035) -------------------------------

async function onManualAccept(entry: LedgerEntry) {
  if (!identity.canWrite) return
  error.value = null
  saving.value++
  if (!loading.value) ledgerRead++
  try {
    await acceptManualMatch(accountId(), entry.id)
    await loadTail()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    saving.value--
  }
}

async function onManualUnmatch(entry: LedgerEntry) {
  if (!identity.canWrite) return
  error.value = null
  saving.value++
  if (!loading.value) ledgerRead++
  try {
    await unmatchManualMatch(accountId(), entry.id)
    await loadTail()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    saving.value--
  }
}

function onReconciled() {
  // The dialog already closed; refresh so the new proposed/matched link (or
  // the cleared rejected link) is reflected in the ledger.
  void loadTail()
}

onMounted(() => {
  void loadTail()
  void labelsStore.load().catch((err: unknown) => {
    error.value = err instanceof Error ? err.message : String(err)
  })
})

// The same LedgerView component is reused when navigating between
// `/accounts/:id` routes (e.g. switching accounts from the sidebar). Without a
// watcher on the route param, `onMounted` only runs once, so the ledger would
// keep showing the previously selected account. Reload + clear selection on
// every account change.
watch(
  () => props.id,
  () => {
    selectedEntry.value = null
    selectedIds.value = new Set()
    showLabelModal.value = false
    labelEntry.value = null
    // Drop the previous account's rows immediately so the new account's
    // loading overlay renders over an empty table instead of stale data, and
    // hold it for a short minimum so the switch reads as "loading" (see
    // loadTail's minLoadingMs).
    entries.value = []
    loadTail({ minLoadingMs: 200 })
  },
)

useServerRefresh(
  refreshLedger,
  'database',
  () =>
    loading.value ||
    loadingOlder.value ||
    saving.value > 0 ||
    showLabelModal.value ||
    reconcileOpen.value,
)

onBeforeUnmount(() => {
  ledgerRead++
})

// Exposed for unit tests to drive the paging deterministically.
defineExpose({ loadTail, loadOlder, entries, prevCursor })
</script>

<template>
  <section class="ledger-view" data-test="ledger-view">
    <header class="mn-title-bar">
      <h1 class="mn-page-title">
        <Landmark :size="18" aria-hidden="true" />
        {{ account?.name ?? 'Ledger' }}
      </h1>
      <TitleBarActions />
    </header>

    <div class="ledger-content mn-page-body">
      <p v-if="error" class="error" data-test="ledger-error">{{ error }}</p>

      <!-- A HELOC gets a summary of both sides of the facility above its
           transactions (story #0179); every other account kind is unchanged. -->
      <HelocSummary
        v-if="account && account.kind === 'heloc'"
        :key="account.id"
        :account="account"
        @updated="store.load()"
      />

      <div class="ledger-body">
        <div class="ledger-table">
          <LedgerVirtualScroll
            :entries="entries"
            :loading="loading || loadingOlder"
            :selected-id="selectedEntry?.id"
            :footer-total="account?.current_balance ?? null"
            :scroll-key="scrollKey"
            :selected-ids="[...selectedIds]"
            @select="onSelect"
            @accept="onAccept"
            @unmatch="onUnmatch"
            @change="openReconcile"
            @match="openReconcile"
            @manual-accept="onManualAccept"
            @manual-unmatch="onManualUnmatch"
            @load-previous="loadOlder"
            @toggle-selection="toggleSelection"
            @set-label="openLabelModal"
            @edit-label="openEntryLabel"
          />
        </div>

        <!-- The editor exists only to create, change, and delete ledger
             entries, so a read-only viewer gets the transactions alone. -->
        <div v-if="identity.canWrite" class="editor-pane">
          <LedgerEditorPanel
            :entry="selectedEntry"
            :account-id="accountId()"
            :accounts="store.accounts"
            @submit="onSubmit"
            @delete="onDelete"
            @cancel="onNew"
          />
        </div>
      </div>
    </div>

    <ReconciliationDialog
      v-if="identity.canWrite"
      :open="reconcileOpen"
      :entry="reconcileEntry"
      :account-id="accountId()"
      @update:open="reconcileOpen = $event"
      @reconciled="onReconciled"
    />

    <SetLabelDialog
      v-if="identity.canWrite && showLabelModal"
      :count="labelEntry ? 1 : selectedIds.size"
      :current="currentLabelId"
      :saving="savingLabel"
      @confirm="confirmLabelChange"
      @cancel="showLabelModal = false"
    />
  </section>
</template>

<style scoped>
.ledger-view {
  display: flex;
  flex-direction: column;
  height: 100%;
  padding: 0;
  box-sizing: border-box;
  overflow: hidden;
}
.ledger-content {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.ledger-body {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
  overflow: hidden;
}
/* The table fills the remaining space and scrolls internally (never the
   page); the editor pane is a fixed-height band below it. */
.ledger-table {
  flex: 1;
  min-height: 0;
  overflow: hidden;
}
/* Light-blue surface distinguishes the editor from the white ledger grid
   above it. No fixed height and no scroller: the pane is exactly as tall as the
   form inside it, so the ledger keeps every row the form does not need. */
.editor-pane {
  flex: 0 0 auto;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  box-shadow: var(--shadow-1);
}
.error {
  color: var(--color-danger);
}
</style>
