<script setup lang="ts">
import { Plus, Save, Trash2 } from '@lucide/vue'
import { computed, ref, watch } from 'vue'

import LabelSelect from '@/components/LabelSelect.vue'

import type { LedgerMutation } from '@/api/ledger'
import type { Account, LedgerEntry, Label } from '@/api/types'

const props = defineProps<{
  entry: LedgerEntry | null
  /** The account this editor is opened on (the From side of a transfer). */
  accountId: number
  /** Every account, for the transfer To dropdown. */
  accounts: Account[]
}>()

export type EditorKind = 'withdrawal' | 'deposit' | 'transfer'

interface LedgerEntryForm {
  date: string
  amount: string
  kind: EditorKind
  payee?: string | null
  memo: string | null
  check_num: string | null
  label_id?: number | null
  to_account_id?: number | null
}

const emit = defineEmits<{
  (e: 'submit', payload: LedgerEntryForm, edits: LedgerMutation): void
  (e: 'delete', entryId: number): void
  (e: 'cancel'): void
}>()

const kind = ref<EditorKind>('withdrawal')
const date = ref('')
const amount = ref('')
const payee = ref('')
const memo = ref('')
const check_num = ref('')
const label = ref<Label | null>(null)
const transferTo = ref<number | null>(null)

/** The account the editor is anchored to: the current account for a new entry,
 *  and — for an edited transfer leg — the leg's From account. */
const anchorAccountId = computed<number>(() => {
  if (!isNew()) {
    const from = props.entry?.transfer?.from_account_id
    if (props.entry && from != null) return from
  }
  return props.accountId
})

const anchorAccount = computed<Account | null>(() => {
  const id = anchorAccountId.value
  return props.accounts.find((a) => a.id === id) ?? null
})

// Other accounts a transfer can move money TO (never the From account).
const transferTargets = computed<Account[]>(() =>
  props.accounts.filter((a) => a.id !== anchorAccountId.value),
)

/**
 * Choose the editor tab for an entry being edited: a transfer leg always opens
 * the Transfer tab; a kinded row opens its kind; an unkinded (legacy) row is
 * inferred from its sign — negative money-out is a Withdrawal, positive a
 * Deposit.
 */
function kindForEntry(entry: LedgerEntry | null): EditorKind {
  if (!entry) return 'withdrawal'
  if (entry.kind === 'transfer' || entry.transfer) return 'transfer'
  if (entry.kind === 'deposit') return 'deposit'
  if (entry.kind === 'withdrawal') return 'withdrawal'
  return parseFloat(entry.amount) < 0 ? 'withdrawal' : 'deposit'
}

let original: LedgerEntryForm | undefined
const isTransfer = () => kind.value === 'transfer'
const isNew = () => props.entry == null

watch(
  () => props.entry,
  (entry) => {
    label.value = entry?.label ?? null
    const current = kindForEntry(entry)
    kind.value = current
    if (entry) {
      date.value = entry.date
      // Amounts are unsigned in the kinded editor; the backend derives the sign.
      amount.value = String(Math.abs(parseFloat(entry.amount)))
      payee.value = entry.payee
      memo.value = entry.memo ?? ''
      check_num.value = entry.check_num ?? ''
      if (entry.transfer) {
        transferTo.value = entry.transfer.to_account_id
      } else {
        transferTo.value = null
      }
    } else {
      date.value = ''
      amount.value = ''
      payee.value = ''
      memo.value = ''
      check_num.value = ''
      transferTo.value = null
    }
    original = entry ? readForm() : undefined
  },
  { immediate: true },
)

// On edit the transfer's From/To accounts are fixed; only create picks a To.
const isEditTransfer = () => isTransfer() && !isNew()

function selectKind(next: EditorKind) {
  kind.value = next
}

function readForm(): LedgerEntryForm {
  const form: LedgerEntryForm = {
    date: date.value,
    amount: String(amount.value),
    kind: kind.value,
    payee: isTransfer() ? undefined : payee.value.trim() || null,
    memo: memo.value || null,
    check_num: isTransfer() ? null : check_num.value || null,
  }
  form.label_id = label.value?.id ?? null
  if (isTransfer()) {
    // From is the anchor account; To is the selected target (create) or the
    // fixed destination (edit). Equal accounts are prevented by the target list.
    form.to_account_id = transferTo.value
  }
  return form
}

function submit() {
  const form = readForm()
  const edits: LedgerMutation = { ...form }
  if (original) {
    for (const field of Object.keys(form) as (keyof LedgerEntryForm)[]) {
      if (form[field] === original[field]) delete edits[field]
    }
    if (form.kind !== original.kind) {
      edits.amount = form.amount
    } else if (
      props.entry?.kind === 'manual' &&
      form.kind === 'withdrawal' &&
      edits.amount !== undefined
    ) {
      // The API preserves the signed amount on a legacy manual row.
      edits.amount = `-${edits.amount}`
    }
    // A linked transfer uses the paired-write path for shared fields.
    if (
      form.kind === 'transfer' &&
      props.entry?.transfer &&
      (['amount', 'date', 'memo', 'payee'] as const).some((field) => field in edits)
    )
      edits.kind = 'transfer'
  }
  emit('submit', form, edits)
}
</script>

<template>
  <form class="editor" data-test="editor" @submit.prevent="submit">
    <div class="tabs" role="tablist" data-test="kind-tabs">
      <button
        v-for="t in ['withdrawal', 'deposit', 'transfer'] as const"
        :key="t"
        type="button"
        class="tab"
        :class="{ active: kind === t }"
        role="tab"
        :aria-selected="kind === t"
        :data-test="`tab-${t}`"
        @click="selectKind(t)"
      >
        {{ t[0].toUpperCase() + t.slice(1) }}
      </button>
    </div>

    <div
      v-if="entry && entry.status === 'imported_edited'"
      class="override-warning"
      :title="`original: ${entry.original_amount ?? ''} on ${entry.original_date ?? ''} · ${entry.original_payee ?? ''}`"
      data-test="override-warning"
    >
      ⚠ Edited since import — the original imported values are retained.
    </div>

    <!-- Named grid areas keep fields aligned while actions stay below them. -->
    <div class="form-columns" :class="isTransfer() ? 'transfer' : 'entry'">
      <!-- Transfer: From/To accounts + date + amount, no payee/check#. -->
      <template v-if="isTransfer()">
        <label class="mn-field f-from">
          <span>From</span>
          <select
            class="mn-input"
            :value="anchorAccountId"
            data-test="field-transfer-from"
            disabled
          >
            <option :value="anchorAccountId">
              {{ anchorAccount?.name ?? '—' }}
            </option>
          </select>
        </label>
        <label class="mn-field f-to">
          <span>To</span>
          <select
            v-model="transferTo"
            class="mn-input"
            data-test="field-transfer-to"
            :disabled="isEditTransfer()"
            required
          >
            <option :value="null" disabled hidden>Select account</option>
            <option v-for="a in transferTargets" :key="a.id" :value="a.id">
              {{ a.name }}
            </option>
          </select>
        </label>
        <label class="mn-field f-date">
          <span>Date</span>
          <input
            v-model="date"
            type="date"
            class="mn-input"
            data-test="field-date"
            :required="!isTransfer()"
          />
        </label>
        <label class="mn-field f-amount">
          <span>Amount</span>
          <input
            v-model="amount"
            type="number"
            min="0.01"
            step="0.01"
            class="mn-input amount"
            data-test="field-amount"
            required
          />
        </label>
      </template>

      <!-- Withdrawal / Deposit: payee + memo + check# + date + unsigned amount. -->
      <template v-else>
        <label class="mn-field f-payee">
          <span>Payee</span>
          <input v-model="payee" class="mn-input" data-test="field-payee" required />
        </label>
        <label class="mn-field f-memo">
          <span>Memo</span>
          <input v-model="memo" class="mn-input" data-test="field-memo" />
        </label>
        <label class="mn-field f-check">
          <span>Check #</span>
          <input v-model="check_num" class="mn-input" data-test="field-check" />
        </label>
        <label class="mn-field f-date">
          <span>Date</span>
          <input
            v-model="date"
            type="date"
            class="mn-input"
            data-test="field-date"
            required
          />
        </label>
        <label class="mn-field f-amount">
          <span>Amount</span>
          <input
            v-model="amount"
            type="number"
            min="0.01"
            step="0.01"
            class="mn-input amount"
            data-test="field-amount"
            required
          />
        </label>
      </template>

      <label class="mn-field f-budget">
        <span>Label</span>
        <LabelSelect v-model="label" data-test="ledger-label" />
      </label>

      <div class="actions">
        <button
          type="submit"
          class="mn-btn mn-btn--accent mn-btn--sm"
          data-test="save"
          :data-mode="isNew() ? 'create' : 'edit'"
        >
          <Plus v-if="isNew()" :size="15" aria-hidden="true" />
          <Save v-else :size="15" aria-hidden="true" />
          {{ isNew() ? 'Add transaction' : 'Save changes' }}
        </button>
        <button
          v-if="!isNew()"
          type="button"
          class="mn-btn mn-btn--danger mn-btn--sm"
          data-test="delete"
          @click="entry && emit('delete', entry.id)"
        >
          <Trash2 :size="15" aria-hidden="true" />
          Delete
        </button>
        <button
          v-if="!isNew()"
          type="button"
          class="mn-btn mn-btn--ghost mn-btn--sm"
          data-test="cancel"
          @click="emit('cancel')"
        >
          Cancel
        </button>
      </div>
    </div>
  </form>
</template>

<style scoped>
/* Content-sized editor band below the ledger; actions follow the fields. */
.editor {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 0 14px 10px;
  box-sizing: border-box;
}
/* Real tab bar: the tabs sit on a full-width underline attached to the top
   edge of the pane, sized to their labels. The active tab keeps its own accent
   underline and rounds its top corners so it reads as connected to the tab,
   not as a filled button. */
.tabs {
  display: flex;
  gap: 2px;
  min-width: 0;
  margin: 0 -14px;
  padding: 0 14px;
  border-bottom: 1px solid var(--color-border);
}
.tab {
  padding: 7px 14px;
  font-size: 13px;
  font-weight: 600;
  border: none;
  border-bottom: 2px solid transparent;
  border-radius: var(--radius-sm) var(--radius-sm) 0 0;
  background: transparent;
  color: var(--color-text-muted);
  cursor: pointer;
  margin-bottom: -1px;
  transition:
    color 120ms ease,
    background-color 120ms ease;
}
.tab:hover {
  color: var(--color-text);
  background: var(--color-primary-tint);
}
.tab.active,
.tab.active:hover {
  color: var(--color-accent-strong);
  border-bottom-color: var(--color-accent-strong);
  background: transparent;
}
/* Named areas place fields in two columns while preserving DOM tab order.
   Actions span the last row. */
.form-columns {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 8px 20px;
  align-content: start;
}
.form-columns.entry {
  grid-template-areas:
    'payee memo'
    'check date'
    'budget amount'
    'actions actions';
}
/* Stack account selectors on the left and Date/Amount on the right. */
.form-columns.transfer {
  grid-template-areas:
    'from date'
    'to amount'
    'budget .'
    'actions actions';
}
.f-payee {
  grid-area: payee;
}
.f-budget {
  grid-area: budget;
}
.f-memo {
  grid-area: memo;
}
.f-check {
  grid-area: check;
}
.f-from {
  grid-area: from;
}
.f-to {
  grid-area: to;
}
.f-date {
  grid-area: date;
}
.f-amount {
  grid-area: amount;
}
/* Ledger-entry fields: label sits to the LEFT of the input (not above), and
   inputs are more compact. scoped to .editor so the shared .mn-field/.mn-input
   classes keep their stacked layout elsewhere. */
.editor .mn-field {
  flex-direction: row;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.editor .mn-field > span {
  min-width: 60px;
  flex-shrink: 0;
}
.editor .mn-input {
  padding: 4px 8px;
  font-size: 13px;
  flex: 1;
  min-width: 0;
}
.editor .f-budget {
  display: grid;
  grid-template-columns: 60px minmax(0, 1fr);
  gap: 4px 8px;
}
.f-budget select {
  width: 100%;
  text-overflow: ellipsis;
}
.amount {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
}
/* Align actions with the right edge of the form. */
.actions {
  grid-area: actions;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}
.override-warning {
  background: var(--color-accent-tint);
  color: var(--color-accent-strong);
  padding: 5px 10px;
  border-radius: var(--radius-md);
  font-size: 12px;
}
</style>
