<script setup lang="ts">
/**
 * HELOC account summary (story #0179).
 *
 * A home-equity line is both a debt and a source of available credit, and this
 * panel is where both sides are visible at once. Its whole design job is to
 * keep three sources apart so no figure is mistaken for another kind of truth:
 *
 * - **From your transactions** — the signed balance. Negative when the
 *   facility owes money, exactly as a credit card reads everywhere midinero
 *   labels a value "Balance". The positive magnitude appears only under the
 *   explicit label "Amount owed", and never replaces the signed balance in
 *   shared account data.
 * - **Calculated** — available credit and utilization, derived from that
 *   balance and the recorded credit limit. Absent (not zero) when no limit is
 *   on record.
 * - **Reported by your lender** — amount due, due date, payoff, interest
 *   totals and late fees, each carrying the snapshot's as-of date, and marked
 *   stale once that date is older than the documented threshold.
 *
 * The panel deliberately shows no accrued interest, no principal/interest
 * allocation and no payoff schedule: the MVP cannot derive them from the
 * available data, so it does not pretend to.
 *
 * It sits above a ledger, so it is a **disclosure**, not a dashboard: collapsed
 * it is a single line carrying the headline figure from each of the three
 * sources — still chip-labelled, because a compact row must not blur where a
 * number came from — and expanded it is the full three-panel breakdown. The
 * choice persists under `midinero.helocDetailsExpanded`, mirroring the manual
 * localStorage pattern in `stores/privacy.ts`. The expanded panels stay mounted
 * (`v-show`) so collapsing never re-fetches or loses editor state.
 */
import { CalendarClock, ChevronDown, Info, TriangleAlert } from '@lucide/vue'
import { computed, ref, watch } from 'vue'

import { getHelocDetail } from '@/api/accounts'
import type { Account, HelocDetail } from '@/api/types'
import { formatMoney, parseAmount } from '@/utils/money'
import HelocSnapshotDialog from '@/components/HelocSnapshotDialog.vue'
import { useServerRefresh } from '@/stores/dataSync'
import { useIdentityStore } from '@/stores/identity'

// A lender snapshot is a financial record, so the button that records one — and
// the dialog behind it — are absent for a read-only viewer (#0188). Every figure
// on this summary stays readable.
const identity = useIdentityStore()

const props = defineProps<{ account: Account }>()
const emit = defineEmits<{ (e: 'updated'): void }>()

const EXPANDED_KEY = 'midinero.helocDetailsExpanded'

/** Read the persisted disclosure state, defaulting to collapsed. */
function loadExpanded(): boolean {
  try {
    return JSON.parse(localStorage.getItem(EXPANDED_KEY) ?? 'false') === true
  } catch {
    return false
  }
}

const detail = ref<HelocDetail | null>(null)
const loading = ref(false)
const error = ref<string | null>(null)
const editing = ref(false)
const expanded = ref(loadExpanded())

function toggleExpanded(): void {
  expanded.value = !expanded.value
  try {
    localStorage.setItem(EXPANDED_KEY, JSON.stringify(expanded.value))
  } catch {
    // Persistence is best-effort; the in-memory state still applies.
  }
}

let request = 0
async function load() {
  const current = ++request
  loading.value = true
  error.value = null
  try {
    const loaded = await getHelocDetail(props.account.id)
    if (current === request) detail.value = loaded
  } catch (err) {
    if (current === request)
      error.value = err instanceof Error ? err.message : String(err)
    return false
  } finally {
    if (current === request) loading.value = false
  }
}

watch(() => props.account.id, load, { immediate: true })
useServerRefresh(load, 'database', () => loading.value || editing.value)

/**
 * A money string for display, or the unavailable marker when the value is
 * absent. A genuine `"0.00"` renders as `$0.00` — only `null` is "—".
 */
function money(value: string | null | undefined): string {
  return value == null ? '—' : formatMoney(parseAmount(value))
}

function percent(value: string | null | undefined): string {
  return value == null ? '—' : `${Number(value).toFixed(1)}%`
}

function rate(value: string | null | undefined): string {
  return value == null ? '—' : `${value}%`
}

function day(value: string | null | undefined): string {
  return value == null || value === '' ? '—' : value
}

/**
 * The signed balance is the shared value. A positive balance is an
 * overpayment, which the zero-floored "Amount owed" derivation would otherwise
 * hide, so it is named for what it is.
 */
const hasAccountCredit = computed(
  () => detail.value != null && parseAmount(detail.value.derived.account_credit) > 0,
)

const snapshot = computed(() => detail.value?.snapshot ?? null)
const stale = computed(() => detail.value?.snapshot_stale === true)

function onSaved(updated: HelocDetail) {
  request++
  loading.value = false
  detail.value = updated
  // The terms may have changed, so let the account list refresh too.
  emit('updated')
}
</script>

<template>
  <section class="heloc-summary" data-test="heloc-summary">
    <p v-if="error" class="mn-error" data-test="heloc-summary-error">{{ error }}</p>
    <p v-else-if="loading && !detail" class="muted" data-test="heloc-summary-loading">
      Loading…
    </p>

    <template v-else-if="detail">
      <!-- Collapsed, this row is the entire summary: one headline figure per
           source, each still under its own provenance chip. -->
      <div class="strip" data-test="heloc-strip">
        <span class="strip-group">
          <span class="provenance">ledger</span>
          <span class="strip-figure">
            <span class="strip-label">Balance</span>
            <span class="amount" data-test="heloc-strip-balance">{{
              money(detail.derived.balance)
            }}</span>
          </span>
        </span>

        <span class="strip-group">
          <span class="provenance">derived</span>
          <span class="strip-figure">
            <span class="strip-label">Available</span>
            <span class="amount" data-test="heloc-strip-available">{{
              money(detail.derived.available_credit)
            }}</span>
          </span>
          <span class="strip-figure">
            <span class="strip-label">Utilization</span>
            <span class="amount" data-test="heloc-strip-utilization">{{
              percent(detail.derived.utilization_percent)
            }}</span>
          </span>
        </span>

        <span class="strip-group">
          <span class="provenance">lender</span>
          <template v-if="snapshot">
            <span class="strip-figure">
              <span class="strip-label">Due</span>
              <span class="amount" data-test="heloc-strip-amount-due">{{
                money(snapshot.amount_due)
              }}</span>
            </span>
            <span class="strip-figure">
              <CalendarClock :size="12" aria-hidden="true" />
              <span class="amount" data-test="heloc-strip-due-date">{{
                day(snapshot.next_due_date)
              }}</span>
            </span>
            <TriangleAlert
              v-if="stale"
              class="stale-icon"
              :size="13"
              data-test="heloc-strip-stale"
              :aria-label="`Lender figures are more than ${detail.stale_after_days} days old`"
            />
          </template>
          <span v-else class="muted" data-test="heloc-strip-no-snapshot"
            >none recorded</span
          >
        </span>

        <button
          type="button"
          class="mn-btn mn-btn--sm toggle"
          data-test="heloc-toggle-details"
          :aria-expanded="expanded"
          @click="toggleExpanded"
        >
          {{ expanded ? 'Hide details' : 'Details' }}
          <ChevronDown
            :size="13"
            :class="['chevron', { up: expanded }]"
            aria-hidden="true"
          />
        </button>
      </div>

      <div v-show="expanded" data-test="heloc-details">
        <div class="panels">
          <article class="panel" data-test="heloc-ledger-panel">
            <h3 class="panel-title">
              From your transactions
              <span class="provenance">ledger</span>
            </h3>
            <dl class="figures">
              <div class="figure">
                <dt>Balance</dt>
                <dd class="amount" data-test="heloc-balance">
                  {{ money(detail.derived.balance) }}
                </dd>
              </div>
              <div v-if="hasAccountCredit" class="figure" data-test="heloc-credit-row">
                <dt>Account credit</dt>
                <dd class="amount" data-test="heloc-account-credit">
                  {{ money(detail.derived.account_credit) }}
                </dd>
              </div>
              <div v-else class="figure">
                <dt>Amount owed</dt>
                <dd class="amount" data-test="heloc-amount-owed">
                  {{ money(detail.derived.amount_owed) }}
                </dd>
              </div>
            </dl>
          </article>

          <article class="panel" data-test="heloc-derived-panel">
            <h3 class="panel-title">
              Calculated
              <span class="provenance">derived</span>
            </h3>
            <dl class="figures">
              <div class="figure">
                <dt>Available credit</dt>
                <dd class="amount" data-test="heloc-available-credit">
                  {{ money(detail.derived.available_credit) }}
                </dd>
              </div>
              <div class="figure">
                <dt>Credit limit</dt>
                <dd class="amount" data-test="heloc-credit-limit">
                  {{ money(detail.account.credit_limit) }}
                </dd>
              </div>
              <div class="figure">
                <dt>Utilization</dt>
                <dd class="amount" data-test="heloc-utilization">
                  {{ percent(detail.derived.utilization_percent) }}
                </dd>
              </div>
              <div class="figure">
                <dt>Interest rate</dt>
                <dd class="amount" data-test="heloc-rate">
                  {{ rate(detail.account.interest_rate) }}
                </dd>
              </div>
            </dl>
          </article>

          <article class="panel lender" data-test="heloc-lender-panel">
            <h3 class="panel-title">
              Reported by your lender
              <span v-if="snapshot" class="provenance as-of" data-test="heloc-as-of">
                <CalendarClock :size="12" aria-hidden="true" />
                as of {{ snapshot.as_of }}
              </span>
            </h3>

            <p v-if="!snapshot" class="muted" data-test="heloc-no-snapshot">
              No lender figures recorded yet. Your balance and available credit above
              still come from your transactions.
            </p>

            <template v-else>
              <p v-if="stale" class="stale" data-test="heloc-stale">
                <TriangleAlert :size="14" aria-hidden="true" />
                These figures are more than {{ detail.stale_after_days }} days old.
              </p>
              <dl class="figures lender-figures">
                <div class="figure">
                  <dt>Amount due</dt>
                  <dd class="amount" data-test="heloc-amount-due">
                    {{ money(snapshot.amount_due) }}
                  </dd>
                </div>
                <div class="figure">
                  <dt>Due date</dt>
                  <dd class="amount" data-test="heloc-next-due-date">
                    {{ day(snapshot.next_due_date) }}
                  </dd>
                </div>
                <div class="figure">
                  <dt>Payoff amount</dt>
                  <dd class="amount" data-test="heloc-payoff-amount">
                    {{ money(snapshot.payoff_amount) }}
                  </dd>
                </div>
                <div class="figure">
                  <dt>Payoff good through</dt>
                  <dd class="amount" data-test="heloc-payoff-through-date">
                    {{ day(snapshot.payoff_through_date) }}
                  </dd>
                </div>
                <div class="figure">
                  <dt>Interest this year</dt>
                  <dd class="amount" data-test="heloc-interest-ytd">
                    {{ money(snapshot.interest_ytd) }}
                  </dd>
                </div>
                <div class="figure">
                  <dt>Interest last year</dt>
                  <dd class="amount" data-test="heloc-interest-prior-year">
                    {{ money(snapshot.interest_prior_year) }}
                  </dd>
                </div>
                <div class="figure">
                  <dt>Late fees</dt>
                  <dd class="amount" data-test="heloc-late-fees">
                    {{ money(snapshot.late_fees) }}
                  </dd>
                </div>
              </dl>
            </template>

            <button
              v-if="identity.canWrite"
              type="button"
              class="mn-btn mn-btn--sm"
              data-test="heloc-edit-snapshot"
              @click="editing = true"
            >
              {{ snapshot ? 'Update lender figures' : 'Add lender figures' }}
            </button>
          </article>
        </div>

        <p class="disclaimer" data-test="heloc-disclaimer">
          <Info :size="13" aria-hidden="true" />
          midinero does not calculate accrued interest, how a payment splits between
          principal and interest, or a payoff schedule.
        </p>
      </div>

      <HelocSnapshotDialog
        v-if="identity.canWrite"
        v-model:open="editing"
        :account="detail.account"
        :snapshot="snapshot"
        @saved="onSaved"
      />
    </template>
  </section>
</template>

<style scoped>
.heloc-summary {
  margin-bottom: 10px;
}
/* Collapsed state: one wrapping row, so the ledger below keeps its height. */
.strip {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 14px;
  padding: 5px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
}
.strip-group {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.strip-figure {
  display: inline-flex;
  align-items: baseline;
  gap: 5px;
  min-width: 0;
}
.strip-figure svg {
  align-self: center;
  color: var(--color-text-muted);
}
.strip-label {
  font-size: 12px;
  color: var(--color-text-muted);
  white-space: nowrap;
}
.stale-icon {
  color: var(--color-danger);
}
.toggle {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.chevron {
  transition: transform 120ms ease;
}
.chevron.up {
  transform: rotate(180deg);
}
.panels {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px;
  margin-top: 8px;
}
.panel {
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  padding: 10px 12px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}
.panel-title {
  margin: 0;
  font-size: 12px;
  font-weight: 600;
  color: var(--color-text);
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
/* The provenance chip is the whole point of the layout: it names where the
   numbers under it came from, so a derivation never reads as a lender fact. */
.provenance {
  font-size: 10px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--color-text-muted);
  border: 1px solid var(--color-border);
  border-radius: 999px;
  padding: 1px 6px;
  background: var(--color-bg);
  white-space: nowrap;
}
.as-of {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  text-transform: none;
  letter-spacing: 0;
}
.figures {
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
/* The lender reports the most figures; two columns keep the expanded block
   from being twice the height of the panels beside it. */
.lender-figures {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 4px 16px;
}
.figure {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
}
.figure dt {
  font-size: 12px;
  color: var(--color-text-muted);
  white-space: nowrap;
}
.figure dd {
  margin: 0;
}
.amount {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  font-size: 13px;
  text-align: right;
}
.stale {
  display: flex;
  align-items: center;
  gap: 5px;
  margin: 0;
  font-size: 12px;
  color: var(--color-danger);
}
.muted {
  margin: 0;
  font-size: 12px;
  color: var(--color-text-muted);
}
.disclaimer {
  display: flex;
  align-items: center;
  gap: 5px;
  margin: 8px 0 0;
  font-size: 11px;
  color: var(--color-text-muted);
}
.lender button {
  align-self: flex-start;
  margin-top: auto;
}
</style>
