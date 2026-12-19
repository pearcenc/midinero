<script setup lang="ts">
/**
 * Reconciliation screen (Phase 6).
 *
 * Opens from the super row's "Change" button (a proposed link exists) or from
 * an unmatched imported row's "Match to bill" affordance. Two choices via a
 * radio:
 *
 *   1. "Don't match these transactions" — rejects the proposed/manual link
 *      (status=rejected) so the ledger row returns to normal.
 *   2. "Match to a different item" — a grid of every bill or deposit (by the
 *      entry's sign), each revealing its current next occurrence. Selecting one
 *      creates/refreshes a `proposed` link to that occurrence.
 *
 * After any selection we emit `reconciled` and return to the ledger. Manual
 * match always requires an explicit Accept afterwards — the bank's values win.
 */
import { computed, ref, watch } from 'vue'

import { matchReconciliation, rejectReconciliation } from '@/api/ledger'
import { useServerRefresh } from '@/stores/dataSync'
import { listRecurring } from '@/api/recurring'
import type { LedgerEntry, RecurringGridRow } from '@/api/types'
import { formatMoney, parseAmount } from '@/utils/money'

const props = defineProps<{
  open: boolean
  entry: LedgerEntry | null
  accountId: number
}>()

const emit = defineEmits<{
  (e: 'update:open', value: boolean): void
  (e: 'reconciled'): void
}>()

const mode = ref<'match' | 'reject'>('match')
const items = ref<RecurringGridRow[]>([])
const loading = ref(false)
const saving = ref(false)
const error = ref<string | null>(null)

const hasProposedLink = computed(
  () => props.entry?.reconciliation?.status === 'proposed',
)
// The entry's sign picks the grid: negative -> bills, positive -> deposits.
const entryKind = computed<'bill' | 'deposit'>(() => {
  const amt = parseAmount(props.entry?.amount ?? '0')
  return amt > 0 ? 'deposit' : 'bill'
})
const kindLabel = computed(() => (entryKind.value === 'deposit' ? 'deposit' : 'bill'))
const title = computed(() => (hasProposedLink.value ? 'Change match' : 'Match to bill'))

async function loadItems() {
  loading.value = true
  error.value = null
  try {
    const all = await listRecurring()
    items.value = all.filter((row) => row.kind === entryKind.value && !row.budget_only)
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
    return false
  } finally {
    loading.value = false
  }
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      mode.value = 'match'
      error.value = null
      void loadItems()
    }
  },
  { immediate: true },
)

useServerRefresh(
  loadItems,
  'database',
  () => !props.open || loading.value || saving.value,
)

function close() {
  emit('update:open', false)
}

async function onDontMatch() {
  if (!props.entry) return
  saving.value = true
  error.value = null
  try {
    // If there is a proposed link, reject it; otherwise (unmatched row) this is
    // just "never mind, back to the ledger".
    if (hasProposedLink.value) {
      await rejectReconciliation(props.accountId, props.entry.id)
    }
    emit('reconciled')
    close()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    saving.value = false
  }
}

async function onSelect(item: RecurringGridRow) {
  if (!props.entry) return
  saving.value = true
  error.value = null
  try {
    await matchReconciliation(props.accountId, props.entry.id, item.id)
    emit('reconciled')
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
      v-if="open"
      class="mn-overlay mn-overlay--top"
      data-test="reconcile-dialog"
      @mousedown.self="close"
    >
      <div class="mn-dialog mn-dialog--lg" data-test="reconcile-panel">
        <header class="mn-dialog-header">
          <h2 class="mn-section-title mn-section-title--flush">{{ title }}</h2>
          <button
            type="button"
            class="mn-dialog-close"
            data-test="reconcile-close"
            aria-label="Close"
            @click="close"
          >
            &times;
          </button>
        </header>

        <p class="intro">
          <strong>{{ entry?.payee }}</strong>
          &middot; {{ entry ? formatMoney(parseAmount(entry.amount)) : '' }}
        </p>

        <div v-if="error" class="error" data-test="reconcile-error">{{ error }}</div>

        <div class="options">
          <label class="option">
            <input
              v-model="mode"
              type="radio"
              value="reject"
              data-test="recon-option-reject"
            />
            <span>
              <strong>Don't match these transactions</strong>
              <small>Reject the proposal; the ledger row returns to normal.</small>
            </span>
          </label>
          <label class="option">
            <input
              v-model="mode"
              type="radio"
              value="match"
              data-test="recon-option-match"
            />
            <span>
              <strong>Match to a different item</strong>
              <small>
                Pick a {{ kindLabel }} to link; its current occurrence is shown.
              </small>
            </span>
          </label>
        </div>

        <template v-if="mode === 'reject'">
          <p class="hint">
            This unpaid entry will stay in the ledger, just not tied to a scheduled
            {{ kindLabel }}.
          </p>
          <footer class="mn-dialog-actions">
            <button
              type="button"
              class="mn-btn"
              data-test="reconcile-cancel"
              @click="close"
            >
              Cancel
            </button>
            <button
              type="button"
              class="mn-btn mn-btn--danger-solid"
              data-test="reconcile-dont-match"
              :disabled="saving"
              @click="onDontMatch"
            >
              {{ saving ? 'Working…' : "Don't match" }}
            </button>
          </footer>
        </template>

        <template v-else>
          <p v-if="loading" class="hint" data-test="reconcile-loading">
            Loading {{ kindLabel }}s…
          </p>
          <ul v-else class="items" data-test="reconcile-items">
            <li
              v-for="item in items"
              :key="item.id"
              class="item"
              data-test="reconcile-item"
              @click="onSelect(item)"
            >
              <div class="item-main">
                <span class="kind" :class="item.kind">{{ item.kind }}</span>
                <span class="payee">{{ item.payee }}</span>
              </div>
              <div class="item-meta">
                <span class="amt">
                  {{ formatMoney(parseAmount(item.scheduled_amount ?? item.amount)) }}
                </span>
                <span class="due">next {{ item.due_date ?? item.next_date }}</span>
              </div>
            </li>
            <li v-if="!items.length" class="empty" data-test="reconcile-empty">
              No active {{ kindLabel }}s to match to.
            </li>
          </ul>
          <footer class="mn-dialog-actions">
            <button
              type="button"
              class="mn-btn"
              data-test="reconcile-cancel"
              @click="close"
            >
              Cancel
            </button>
          </footer>
        </template>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.intro {
  margin: 0 0 12px;
  color: var(--color-text-muted);
  font-size: 13px;
}
.intro strong {
  color: var(--color-text);
}
.options {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 14px;
}
.option {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  cursor: pointer;
}
.option input {
  margin-top: 3px;
}
.option small {
  display: block;
  color: var(--color-text-muted);
  font-size: 12px;
  margin-top: 2px;
}
.hint {
  color: var(--color-text-muted);
  font-size: 13px;
  margin: 0 0 12px;
}
.error {
  color: var(--color-danger);
  font-size: 13px;
  margin-bottom: 10px;
}
.items {
  list-style: none;
  margin: 0 0 12px;
  padding: 0;
  max-height: 260px;
  overflow-y: auto;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
}
.item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--color-border);
  cursor: pointer;
}
.item:last-child {
  border-bottom: none;
}
.item:hover {
  background: var(--color-primary-tint);
}
.item-main {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.kind {
  font-size: 11px;
  text-transform: uppercase;
  flex: 0 0 auto;
}
.kind.bill {
  color: var(--color-danger);
}
.kind.deposit {
  color: var(--color-primary);
}
.payee {
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.item-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  flex: 0 0 auto;
  color: var(--color-text-muted);
  font-size: 12px;
}
.amt {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  color: var(--color-text);
  font-weight: 600;
}
.empty {
  padding: 14px;
  text-align: center;
  color: var(--color-text-muted);
  font-size: 13px;
}
</style>
