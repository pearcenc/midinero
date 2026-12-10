<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import AccountInput from '@/components/AccountInput.vue'
import PayeeInput from '@/components/PayeeInput.vue'
import LabelSelect from '@/components/LabelSelect.vue'
import { getOverrideImpact, listFrequencies } from '@/api/recurring'
import { useRecurringStore } from '@/stores/recurring'
import { projectEnd } from '@/utils/cadence'

import type {
  Label,
  FrequencyOption,
  Payee,
  RecurringGridRow,
  RecurringKind,
} from '@/api/types'

const props = withDefaults(
  defineProps<{
    open: boolean
    kind: RecurringKind | 'transfer'
    existing?: RecurringGridRow | null
  }>(),
  { existing: null },
)

const emit = defineEmits<{
  (e: 'update:open', open: boolean): void
  (e: 'saved'): void
}>()

const store = useRecurringStore()

const frequencies = ref<FrequencyOption[]>([])
const payee = ref<Payee | null>(null)
const accountId = ref<number | null>(null)
const transfer = computed(() => props.kind === 'transfer')
const toAccountId = ref<number | null>(null)
const amount = ref('')
const label = ref<Label | null>(null)
const memo = ref('')
const nextDate = ref('')
const frequencyKey = ref('monthly')
const ends = ref(false)
const budgetOnly = ref(false)
const isBill = computed(() => props.kind === 'bill')
const dismissesOverdue = computed(
  () =>
    isBill.value &&
    !transfer.value &&
    budgetOnly.value &&
    !!props.existing &&
    !props.existing.budget_only &&
    props.existing.overdue_days > 0,
)
const remaining = ref('')
const saving = ref(false)
const error = ref<string | null>(null)

const isEdit = computed(() => props.existing !== null)
const title = computed(() => {
  const noun = props.kind
  return isEdit.value ? `Edit ${noun}` : `New ${noun}`
})
const payeeLabel = computed(() =>
  props.kind === 'deposit' ? 'Receive from' : 'Pay to',
)
const accountLabel = computed(() =>
  transfer.value
    ? 'From account'
    : props.kind === 'deposit'
      ? 'Deposit to'
      : 'Pay from',
)
const selectedFrequency = computed(() =>
  frequencies.value.find((f) => f.key === frequencyKey.value),
)
const remainingNum = computed(() => {
  if (!remaining.value) return null
  const n = Number(remaining.value)
  return Number.isInteger(n) && n > 0 ? n : null
})

const endHint = computed<string | null>(() => {
  if (
    !ends.value ||
    !nextDate.value ||
    !selectedFrequency.value ||
    !remainingNum.value
  ) {
    return null
  }
  return projectEnd(
    nextDate.value,
    { months: selectedFrequency.value.months, days: selectedFrequency.value.days },
    remainingNum.value,
    nextDate.value === props.existing?.next_date ? props.existing.anchor_day : null,
  )
})

// A schedule change discards the occurrence overrides it strands; say how many
// before the save (#0320). `impactSeq` drops a stale response.
const discardCount = ref(0)
let impactSeq = 0

const scheduleProposal = computed(() => {
  const existing = props.existing
  if (!existing || !nextDate.value || !frequencyKey.value) return null
  const remainingCount = ends.value ? remainingNum.value : null
  if (
    nextDate.value === existing.next_date &&
    frequencyKey.value === existing.frequency &&
    remainingCount === existing.remaining_count
  ) {
    return null
  }
  return {
    id: existing.id,
    next_date: nextDate.value,
    frequency: frequencyKey.value,
    remaining_count: remainingCount,
  }
})

watch(scheduleProposal, async (proposal) => {
  const seq = ++impactSeq
  if (!proposal) {
    discardCount.value = 0
    return
  }
  try {
    const impact = await getOverrideImpact(proposal.id, proposal)
    if (seq === impactSeq) discardCount.value = impact.discarded_count
  } catch {
    if (seq === impactSeq) discardCount.value = 0
  }
})

async function reset() {
  error.value = null
  saving.value = false
  if (props.existing) {
    payee.value =
      props.existing.payee_id == null
        ? null
        : { id: props.existing.payee_id, name: props.existing.payee }
    accountId.value = props.existing.account_id
    toAccountId.value = props.existing.to_account_id ?? null
    budgetOnly.value = props.existing.budget_only
    amount.value = props.existing.amount
    label.value = props.existing.label
    memo.value = props.existing.memo ?? ''
    nextDate.value = props.existing.next_date
    frequencyKey.value = props.existing.frequency
    remaining.value =
      props.existing.remaining_count != null
        ? String(props.existing.remaining_count)
        : ''
    ends.value = props.existing.remaining_count != null
  } else {
    toAccountId.value = null
    budgetOnly.value = false
    payee.value = null
    accountId.value = null
    amount.value = ''
    label.value = null
    memo.value = ''
    nextDate.value = ''
    frequencyKey.value = 'monthly'
    remaining.value = ''
    ends.value = false
  }
  if (frequencies.value.length === 0) {
    try {
      frequencies.value = await listFrequencies()
    } catch (err) {
      if (props.open) error.value = err instanceof Error ? err.message : String(err)
    }
  }
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      void reset()
    }
  },
  { immediate: true },
)

function close() {
  emit('update:open', false)
}

async function save() {
  error.value = null
  if (!transfer.value && !payee.value) {
    error.value = 'Choose or create the payee.'
    return
  }
  if (!accountId.value) {
    error.value = 'Choose the account to pay from / deposit to.'
    return
  }
  if (!amount.value) {
    error.value = 'Enter an amount.'
    return
  }
  if (!nextDate.value) {
    error.value = 'Pick the next payment date.'
    return
  }
  if (!frequencyKey.value) {
    error.value = 'Choose a frequency.'
    return
  }
  if (ends.value && remainingNum.value == null) {
    error.value = 'Remaining transactions must be a whole number of at least 1.'
    return
  }

  if (transfer.value && (!toAccountId.value || toAccountId.value === accountId.value)) {
    error.value = 'Choose a different destination account.'
    return
  }
  saving.value = true
  const payload = {
    kind: transfer.value ? ('bill' as const) : (props.kind as RecurringKind),
    budget_only: isBill.value && !transfer.value && budgetOnly.value,
    to_account_id: transfer.value ? toAccountId.value : null,
    ...(!transfer.value && payee.value ? { payee_id: payee.value.id } : {}),
    account_id: accountId.value,
    // The number input's v-model yields a JS number; send it back as the
    // JSON-safe decimal string the backend expects.
    amount: String(amount.value),
    frequency: frequencyKey.value,
    next_date: nextDate.value,
    remaining_count: ends.value ? remainingNum.value : null,
    memo: memo.value.trim() ? memo.value.trim() : null,
    label_id: transfer.value ? null : (label.value?.id ?? null),
  }
  try {
    if (isEdit.value && props.existing) {
      await store.update(props.existing.id, payload)
    } else {
      await store.add(payload)
    }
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
      data-test="recurring-dialog"
      @mousedown.self="close"
    >
      <form class="mn-dialog" data-test="recurring-form" @submit.prevent="save">
        <header class="mn-dialog-header">
          <h2 class="mn-section-title mn-section-title--flush">{{ title }}</h2>
          <button
            type="button"
            class="mn-dialog-close"
            data-test="recurring-close"
            aria-label="Close"
            @click="close"
          >
            &times;
          </button>
        </header>

        <div v-if="error" class="error" data-test="recurring-error">{{ error }}</div>

        <label v-if="!transfer" class="field">
          <span>{{ payeeLabel }}</span>
          <PayeeInput v-model="payee" />
        </label>

        <label class="field">
          <span>{{ accountLabel }}</span>
          <AccountInput v-model="accountId" />
        </label>

        <label v-if="transfer" class="field" data-test="transfer-destination">
          <span>To account</span>
          <AccountInput v-model="toAccountId" />
        </label>

        <label class="field">
          <span>Amount</span>
          <input
            v-model="amount"
            data-test="amount-input"
            type="number"
            step="0.01"
            min="0.01"
            required
            placeholder="0.00"
          />
        </label>

        <label v-if="!transfer" class="field">
          <span>Label</span>
          <LabelSelect v-model="label" />
        </label>

        <label class="field">
          <span>Memo</span>
          <input
            v-model="memo"
            data-test="memo-input"
            type="text"
            placeholder="Optional note"
          />
        </label>

        <label class="field">
          <span>{{ transfer ? 'Next transfer date' : 'Next payment date' }}</span>
          <input v-model="nextDate" data-test="next-date-input" type="date" required />
        </label>

        <label class="field">
          <span>Frequency</span>
          <select
            v-model="frequencyKey"
            class="mn-input"
            data-test="frequency-select"
            required
          >
            <option value="" disabled>Choose a frequency…</option>
            <option v-for="f in frequencies" :key="f.key" :value="f.key">
              {{ f.label }}
            </option>
          </select>
        </label>

        <label class="field check">
          <input v-model="ends" data-test="ends-checkbox" type="checkbox" />
          <span>This series will end at some point</span>
        </label>

        <div v-if="ends" class="ends-fields">
          <label class="field">
            <span>Remaining transactions</span>
            <input
              v-model="remaining"
              data-test="remaining-input"
              type="number"
              min="1"
              step="1"
              placeholder="1"
            />
          </label>
          <p v-if="endHint" class="hint" data-test="end-hint">
            Final payment on {{ endHint }}
          </p>
        </div>

        <!-- The hint sits in the checkbox's own grid column so it reads as the
             checkbox's explanation, not the form's (#0381). -->
        <div v-if="isBill && !transfer" class="option" data-test="budget-only-option">
          <input
            id="recurring-budget-only"
            v-model="budgetOnly"
            data-test="budget-only-checkbox"
            type="checkbox"
            aria-describedby="recurring-budget-only-hint"
          />
          <label for="recurring-budget-only">Budget only</label>
          <p
            id="recurring-budget-only-hint"
            class="hint option-hint"
            data-test="budget-only-hint"
          >
            For planned spending no single transaction pays, such as groceries. Each
            occurrence is dismissed when its date passes instead of going overdue, and
            it still counts in the forecast and on the Budget page.
          </p>
        </div>

        <p v-if="dismissesOverdue" class="warning" data-test="budget-only-warning">
          This bill is {{ props.existing?.overdue_days }}
          {{ props.existing?.overdue_days === 1 ? 'day' : 'days' }} overdue. Saving it
          as Budget only dismisses every occurrence due before today.
        </p>

        <p v-if="discardCount > 0" class="warning" data-test="override-discard-warning">
          {{ discardCount }} occurrence
          {{ discardCount === 1 ? 'override' : 'overrides' }} will be discarded: the new
          schedule no longer includes
          {{ discardCount === 1 ? 'its date' : 'their dates' }}.
        </p>

        <footer class="mn-dialog-actions">
          <button type="button" class="mn-btn" data-test="cancel" @click="close">
            Cancel
          </button>
          <button
            type="submit"
            class="mn-btn mn-btn--primary"
            data-test="save"
            :disabled="saving || frequencies.length === 0"
          >
            {{ saving ? 'Saving…' : 'Save' }}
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
.field.check {
  flex-direction: row;
  align-items: center;
  gap: 8px;
}
.field.check > span {
  color: var(--color-text);
}
.field input {
  padding: 8px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-bg);
  color: var(--color-text);
}
.ends-fields {
  border-left: 2px solid var(--color-border);
  padding-left: 10px;
  margin-bottom: 12px;
}
.hint {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--color-text-muted);
}
.warning {
  margin: 0 0 12px;
  padding: 8px 10px;
  border-left: 3px solid var(--color-danger);
  font-size: 13px;
  color: var(--color-danger);
}
.error {
  color: var(--color-danger);
  font-size: 13px;
  margin-bottom: 10px;
}

.option {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 6px 8px;
  align-items: center;
}
.option-hint {
  grid-column: 2;
}
</style>
