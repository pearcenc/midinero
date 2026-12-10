<script setup lang="ts">
/**
 * Enter-in-ledger dialog (Phase 3).
 *
 * Turns the current scheduled occurrence into a real ledger entry. Every field
 * is prefilled from the series but overridable for this occurrence only — the
 * account, date, amount, and label land on the ledger row alone, never the
 * series' schedule. "Record Payment" advances the series to its next
 * occurrence; "Cancel" makes no changes.
 */
import { computed, ref, watch } from 'vue'

import AccountInput from '@/components/AccountInput.vue'
import PayeeInput from '@/components/PayeeInput.vue'
import LabelSelect from '@/components/LabelSelect.vue'
import { useAccountsStore } from '@/stores/accounts'
import { useRecurringStore } from '@/stores/recurring'

import type { Label, Payee, RecurringGridRow } from '@/api/types'

const props = defineProps<{
  open: boolean
  row: RecurringGridRow
}>()

const emit = defineEmits<{
  (e: 'update:open', open: boolean): void
  (e: 'saved'): void
}>()

const store = useRecurringStore()
const accounts = useAccountsStore()
const destinationName = computed(
  () =>
    accounts.accounts.find((a) => a.id === props.row.to_account_id)?.name ??
    'the scheduled destination account',
)

const accountId = ref<number | null>(null)
const payee = ref<Payee | null>(null)
const label = ref<Label | null>(null)
const memo = ref('')
const checkNum = ref('')
const entryDate = ref('')
const amount = ref('')
const saving = ref(false)
const error = ref<string | null>(null)

const payeeLabel = computed(() =>
  props.row.kind === 'deposit' ? 'Receive from' : 'Pay to',
)
const accountLabel = computed(() =>
  props.row.kind === 'deposit' ? 'Deposit to' : 'Pay from',
)

function reset() {
  error.value = null
  saving.value = false
  accountId.value = props.row.account_id
  payee.value =
    props.row.payee_id == null
      ? null
      : { id: props.row.payee_id, name: props.row.payee }
  label.value = props.row.label
  memo.value = props.row.memo ?? ''
  checkNum.value = ''
  // Date prefills to the oldest due date (the current occurrence's due date).
  entryDate.value = props.row.due_date ?? props.row.next_date
  // Amount prefills to the occurrence's scheduled amount (positive magnitude).
  amount.value = props.row.scheduled_amount ?? props.row.amount
}

watch(
  () => props.open,
  (open) => {
    if (open) reset()
  },
  { immediate: true },
)

function close() {
  emit('update:open', false)
}

async function record() {
  error.value = null
  if (props.row.to_account_id == null && !payee.value) {
    error.value = 'Choose or create the payee.'
    return
  }
  if (!accountId.value) {
    error.value = 'Choose the account to pay from / deposit to.'
    return
  }
  if (!entryDate.value) {
    error.value = 'Pick the entry date.'
    return
  }
  if (!amount.value) {
    error.value = 'Enter an amount.'
    return
  }

  saving.value = true
  try {
    await store.enter(props.row.id, {
      account_id: accountId.value,
      date: entryDate.value,
      amount: String(amount.value),
      ...(props.row.to_account_id == null && payee.value
        ? { payee_id: payee.value.id }
        : {}),
      memo: memo.value.trim() ? memo.value.trim() : null,
      check_num: checkNum.value.trim() ? checkNum.value.trim() : null,
      label_id: label.value?.id ?? null,
    })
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
      data-test="enter-dialog"
      @mousedown.self="close"
    >
      <form class="mn-dialog" data-test="enter-form" @submit.prevent="record">
        <p v-if="props.row.to_account_id != null" data-test="transfer-entry-hint">
          This creates a linked transfer to {{ destinationName }}.
        </p>
        <header class="mn-dialog-header">
          <h2 class="mn-section-title mn-section-title--flush">
            Enter in ledger — {{ row.payee }}
          </h2>
          <button
            type="button"
            class="mn-dialog-close"
            data-test="enter-close"
            aria-label="Close"
            @click="close"
          >
            &times;
          </button>
        </header>

        <div v-if="error" class="error" data-test="enter-error">{{ error }}</div>

        <label class="field">
          <span>{{ accountLabel }}</span>
          <AccountInput v-model="accountId" />
        </label>

        <label v-if="props.row.to_account_id == null" class="field">
          <span>{{ payeeLabel }}</span>
          <PayeeInput v-model="payee" />
        </label>

        <label class="field">
          <span>Amount</span>
          <input
            v-model="amount"
            data-test="enter-amount"
            type="number"
            step="0.01"
            min="0.01"
            required
            placeholder="0.00"
          />
        </label>

        <div class="row">
          <label class="field">
            <span>Date</span>
            <input v-model="entryDate" data-test="enter-date" type="date" required />
          </label>
          <label class="field">
            <span>Check # <span class="opt">(optional)</span></span>
            <input
              v-model="checkNum"
              data-test="enter-check"
              type="text"
              placeholder="—"
            />
          </label>
        </div>

        <label class="field">
          <span>Label</span>
          <LabelSelect v-model="label" />
        </label>

        <label class="field">
          <span>Memo</span>
          <input
            v-model="memo"
            data-test="enter-memo"
            type="text"
            placeholder="Optional note"
          />
        </label>

        <footer class="mn-dialog-actions">
          <button type="button" class="mn-btn" data-test="enter-cancel" @click="close">
            Cancel
          </button>
          <button
            type="submit"
            class="mn-btn mn-btn--primary"
            data-test="enter-record"
            :disabled="saving"
          >
            {{ saving ? 'Recording…' : 'Record Payment' }}
          </button>
        </footer>
      </form>
    </div>
  </Teleport>
</template>

<style scoped>
.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-bottom: 12px;
}
.field > span {
  font-size: 13px;
  color: var(--color-text-muted);
}
.opt {
  color: var(--color-text-muted);
  font-weight: 400;
}
.row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.field input {
  padding: 8px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-bg);
  color: var(--color-text);
}
.error {
  color: var(--color-danger);
  font-size: 13px;
  margin-bottom: 10px;
}
</style>
