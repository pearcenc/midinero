<script setup lang="ts">
/**
 * HELOC lender-snapshot editor (story #0178).
 *
 * The OFX export supplies transactions and reconciled balances; it does not
 * supply what is due next, the current rate, the payoff the lender would
 * accept, interest totals, or late fees. This form records those *lender
 * reported* figures with an as-of date, alongside the facility's current terms.
 *
 * Three rules the form exists to keep:
 *
 * - **Saving appends.** A submission creates a new dated snapshot; the previous
 *   one is history, not something this form overwrites.
 * - **Blank is not zero.** An empty field is sent as `null` ("the lender did
 *   not report it"), while a typed `0` is sent as `"0"` — a genuine zero. That
 *   is also how a previously-recorded value is cleared.
 * - **Nothing here is calculated.** The dialog collects facts; balance,
 *   available credit and utilization stay derived elsewhere.
 *
 * Values are kept as strings end to end so an exact decimal never passes
 * through a binary float. Validation is deliberately shallow here — the
 * backend is authoritative and rejects the whole submission atomically — but
 * obvious negatives and non-numbers are caught before a round trip.
 */
import { computed, ref, watch } from 'vue'

import { saveHelocSnapshot } from '@/api/accounts'
import type { Account, HelocDetail, HelocSnapshot } from '@/api/types'

const props = defineProps<{
  open: boolean
  account: Account
  snapshot: HelocSnapshot | null
}>()

const emit = defineEmits<{
  (e: 'update:open', open: boolean): void
  (e: 'saved', detail: HelocDetail): void
}>()

/** Money/rate inputs, held as the exact strings the user typed. */
const asOf = ref('')
const creditLimit = ref('')
const interestRate = ref('')
const amountDue = ref('')
const nextDueDate = ref('')
const payoffAmount = ref('')
const payoffThroughDate = ref('')
const interestYtd = ref('')
const interestPriorYear = ref('')
const lateFees = ref('')

const saving = ref(false)
const error = ref<string | null>(null)

function today(): string {
  return new Date().toISOString().slice(0, 10)
}

/**
 * Populate from the latest snapshot so the form is an *edit* of what is on
 * record rather than a blank slate, but date the new entry today — the figures
 * the user is about to confirm are current, and a stale as-of date would make
 * a fresh report look old.
 */
function reset() {
  const snap = props.snapshot
  asOf.value = today()
  creditLimit.value = props.account.credit_limit ?? ''
  interestRate.value = props.account.interest_rate ?? ''
  amountDue.value = snap?.amount_due ?? ''
  nextDueDate.value = snap?.next_due_date ?? ''
  payoffAmount.value = snap?.payoff_amount ?? ''
  payoffThroughDate.value = snap?.payoff_through_date ?? ''
  interestYtd.value = snap?.interest_ytd ?? ''
  interestPriorYear.value = snap?.interest_prior_year ?? ''
  lateFees.value = snap?.late_fees ?? ''
  error.value = null
}

watch(
  () => props.open,
  (open) => {
    if (open) reset()
  },
  { immediate: true },
)

/** An empty field means "not reported" (null); anything else is sent verbatim. */
function optional(value: string): string | null {
  const trimmed = value.trim()
  return trimmed === '' ? null : trimmed
}

const MONEY_FIELDS: { label: string; value: () => string }[] = [
  { label: 'Credit limit', value: () => creditLimit.value },
  { label: 'Interest rate', value: () => interestRate.value },
  { label: 'Amount due', value: () => amountDue.value },
  { label: 'Payoff amount', value: () => payoffAmount.value },
  { label: 'Interest this year', value: () => interestYtd.value },
  { label: 'Interest last year', value: () => interestPriorYear.value },
  { label: 'Late fees', value: () => lateFees.value },
]

/**
 * First problem with the typed values, or null. A blank is always allowed —
 * it means "not reported". A negative or non-numeric entry is not: these are
 * lender-reported magnitudes, and the sign convention lives on the balance,
 * never here.
 */
const validationError = computed<string | null>(() => {
  if (!asOf.value) return 'An as-of date is required.'
  for (const field of MONEY_FIELDS) {
    const raw = field.value().trim()
    if (raw === '') continue
    if (!/^\d*\.?\d+$/.test(raw)) {
      return `${field.label} must be a number without a sign.`
    }
  }
  return null
})

async function onSubmit() {
  const invalid = validationError.value
  if (invalid) {
    error.value = invalid
    return
  }
  saving.value = true
  error.value = null
  try {
    const detail = await saveHelocSnapshot(props.account.id, {
      as_of: asOf.value,
      credit_limit: optional(creditLimit.value),
      interest_rate: optional(interestRate.value),
      amount_due: optional(amountDue.value),
      next_due_date: optional(nextDueDate.value),
      payoff_amount: optional(payoffAmount.value),
      payoff_through_date: optional(payoffThroughDate.value),
      interest_ytd: optional(interestYtd.value),
      interest_prior_year: optional(interestPriorYear.value),
      late_fees: optional(lateFees.value),
    })
    emit('saved', detail)
    emit('update:open', false)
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
      class="mn-overlay"
      data-test="heloc-snapshot-dialog"
      @mousedown.self="emit('update:open', false)"
    >
      <form
        class="mn-dialog heloc-form"
        data-test="heloc-snapshot-form"
        @submit.prevent="onSubmit"
      >
        <h2 class="mn-section-title">Lender-reported figures</h2>
        <p class="mn-dialog-body">
          These come from your lender's account page, not from your transactions. Saving
          records them as a new dated entry — the previous one is kept. Leave a field
          blank if the lender does not report it.
        </p>

        <div class="grid">
          <label class="field">
            <span>As of</span>
            <input
              v-model="asOf"
              class="mn-input"
              type="date"
              data-test="heloc-field-as-of"
              required
            />
          </label>

          <fieldset class="group">
            <legend>Current terms</legend>
            <label class="field">
              <span>Credit limit</span>
              <input
                v-model="creditLimit"
                class="mn-input"
                inputmode="decimal"
                placeholder="Not recorded"
                data-test="heloc-field-credit-limit"
              />
            </label>
            <label class="field">
              <span>Annual interest rate (%)</span>
              <input
                v-model="interestRate"
                class="mn-input"
                inputmode="decimal"
                placeholder="Not recorded"
                data-test="heloc-field-interest-rate"
              />
            </label>
          </fieldset>

          <fieldset class="group">
            <legend>Next payment</legend>
            <label class="field">
              <span>Amount due</span>
              <input
                v-model="amountDue"
                class="mn-input"
                inputmode="decimal"
                placeholder="Not reported"
                data-test="heloc-field-amount-due"
              />
            </label>
            <label class="field">
              <span>Due date</span>
              <input
                v-model="nextDueDate"
                class="mn-input"
                type="date"
                data-test="heloc-field-next-due-date"
              />
            </label>
          </fieldset>

          <fieldset class="group">
            <legend>Payoff</legend>
            <label class="field">
              <span>Payoff amount</span>
              <input
                v-model="payoffAmount"
                class="mn-input"
                inputmode="decimal"
                placeholder="Not reported"
                data-test="heloc-field-payoff-amount"
              />
            </label>
            <label class="field">
              <span>Good through</span>
              <input
                v-model="payoffThroughDate"
                class="mn-input"
                type="date"
                data-test="heloc-field-payoff-through-date"
              />
            </label>
          </fieldset>

          <fieldset class="group">
            <legend>Interest &amp; fees</legend>
            <label class="field">
              <span>Interest this year</span>
              <input
                v-model="interestYtd"
                class="mn-input"
                inputmode="decimal"
                placeholder="Not reported"
                data-test="heloc-field-interest-ytd"
              />
            </label>
            <label class="field">
              <span>Interest last year</span>
              <input
                v-model="interestPriorYear"
                class="mn-input"
                inputmode="decimal"
                placeholder="Not reported"
                data-test="heloc-field-interest-prior-year"
              />
            </label>
            <label class="field">
              <span>Late fees</span>
              <input
                v-model="lateFees"
                class="mn-input"
                inputmode="decimal"
                placeholder="Not reported"
                data-test="heloc-field-late-fees"
              />
            </label>
          </fieldset>
        </div>

        <p v-if="error" class="mn-error" data-test="heloc-snapshot-error">
          {{ error }}
        </p>

        <footer class="mn-dialog-actions">
          <button
            type="button"
            class="mn-btn"
            data-test="heloc-snapshot-cancel"
            @click="emit('update:open', false)"
          >
            Cancel
          </button>
          <button
            type="submit"
            class="mn-btn mn-btn--primary"
            data-test="heloc-snapshot-save"
            :disabled="saving"
          >
            {{ saving ? 'Saving…' : 'Save' }}
          </button>
        </footer>
      </form>
    </div>
  </Teleport>
</template>

<style scoped>
.heloc-form {
  max-width: 560px;
  width: 100%;
}
.grid {
  display: flex;
  flex-direction: column;
  gap: 14px;
  margin-bottom: 16px;
}
.group {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  padding: 10px 12px 12px;
  margin: 0;
}
.group legend {
  font-size: 11px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--color-text-muted);
  padding: 0 4px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--color-text-muted);
  min-width: 0;
}
.field .mn-input {
  width: 100%;
  box-sizing: border-box;
}
</style>
