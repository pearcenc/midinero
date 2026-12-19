<script setup lang="ts">
import { Check, Upload } from '@lucide/vue'
import { computed, onMounted, ref } from 'vue'
import { useAccountsStore } from '@/stores/accounts'

import {
  commitMoneyImport,
  parseMoneyImport,
  getMoneyImportStatus,
} from '@/api/importMoney'
import type {
  MoneyImportPreview,
  MoneyImportSummary,
  MoneyImportStatus,
} from '@/api/types'
import { useServerRefresh } from '@/stores/dataSync'
import TitleBarActions from '@/components/TitleBarActions.vue'
import MoneyImportNotice from '@/components/MoneyImportNotice.vue'
import { formatMoney, parseAmount } from '@/utils/money'
import { useIdentityStore } from '@/stores/identity'

const identity = useIdentityStore()

const store = useAccountsStore()

/** Render a count with a correctly pluralized noun (e.g. "3 ledger entries"). */
function pluralize(n: number, singular: string, plural?: string): string {
  const noun = n === 1 ? singular : (plural ?? `${singular}s`)
  return `${n} ${noun}`
}

const selectedFile = ref<File | null>(null)
const password = ref('')
const preview = ref<MoneyImportPreview | null>(null)
const summary = ref<MoneyImportSummary | null>(null)

const labelNames = ref<Record<string, string>>({})
const confirmed = ref<Record<string, boolean>>({})
const labelsEdited = ref(false)
const unresolvedLabels = computed(() =>
  (preview.value?.label_conflicts ?? []).some((source) => !confirmed.value[source]),
)

const error = ref<string | null>(null)
const parsing = ref(false)
const committing = ref(false)

const importStatus = ref<MoneyImportStatus | null>(null)

let statusRead = 0
async function loadImportStatus() {
  const request = ++statusRead
  const status = await getMoneyImportStatus()
  if (request === statusRead) importStatus.value = status
}

useServerRefresh(loadImportStatus, 'database', () => parsing.value || committing.value)

onMounted(async () => {
  try {
    await loadImportStatus()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
})

function onLabelInput(source: string) {
  labelsEdited.value = true
  confirmed.value[source] = false
}

function onFile(event: Event) {
  const input = event.target as HTMLInputElement
  selectedFile.value = input.files?.[0] ?? null
  preview.value = null
  summary.value = null
  error.value = null
}

function onPassword() {
  preview.value = null
  summary.value = null
  error.value = null
}

async function onParse() {
  if (
    !identity.canWrite ||
    !importStatus.value ||
    importStatus.value.imported ||
    summary.value
  )
    return
  const file = selectedFile.value
  if (!file || !password.value) {
    error.value = 'Choose a .mny file and enter its password first.'
    return
  }
  parsing.value = true
  error.value = null
  summary.value = null
  try {
    preview.value = await parseMoneyImport(file, password.value)
    labelNames.value = Object.fromEntries(
      (preview.value.label_sources ?? []).map((source) => [
        source,
        preview.value?.label_defaults?.[source] ?? '',
      ]),
    )
    confirmed.value = {}
    labelsEdited.value = false
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
    await loadImportStatus().catch(() => undefined)
  } finally {
    parsing.value = false
  }
}

async function onCommit() {
  if (
    !identity.canWrite ||
    !importStatus.value ||
    importStatus.value.imported ||
    summary.value
  )
    return
  const parseId = preview.value?.parse_id
  if (!parseId || unresolvedLabels.value) return
  committing.value = true
  error.value = null
  try {
    if (labelsEdited.value || (preview.value?.label_conflicts?.length ?? 0) > 0) {
      const mapping = Object.fromEntries(
        Object.entries(labelNames.value).map(([source, name]) => [
          source,
          name.trim() || null,
        ]),
      )
      summary.value = await commitMoneyImport(parseId, mapping)
    } else {
      summary.value = await commitMoneyImport(parseId)
    }
    // New accounts may have been created — refresh the shared store (sidebar).
    await Promise.all([store.load(), loadImportStatus()])
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
    await loadImportStatus().catch(() => undefined)
  } finally {
    committing.value = false
  }
}
</script>

<template>
  <section class="import-money-view">
    <header class="mn-title-bar">
      <h1 class="mn-page-title">
        <Upload :size="18" aria-hidden="true" />
        Import from Microsoft Money
      </h1>
      <TitleBarActions />
    </header>

    <div class="import-money-body mn-page-body">
      <!-- Importing writes ledger entries and accounts, so the whole flow is
           absent for a read-only viewer (#0188) rather than failing at commit. -->
      <p v-if="!identity.canWrite" class="muted" data-test="import-read-only">
        Importing is unavailable in this read-only view.
      </p>

      <MoneyImportNotice v-if="importStatus?.imported" :status="importStatus" />
      <p v-else-if="!importStatus" class="muted">
        {{
          error
            ? 'Money import status is unavailable. Reload to retry.'
            : 'Checking Money import status…'
        }}
      </p>
      <p v-else class="muted">
        Moves your accounts, transactions, and scheduled bills and deposits from a Money
        (.mny) file into this database. You can import once: after that, this app is
        your record and Money import is turned off for this database.
      </p>
      <div
        v-if="
          identity.canWrite &&
          importStatus &&
          (!importStatus.imported || selectedFile) &&
          !summary
        "
        class="choose"
      >
        <input
          type="file"
          accept=".mny"
          class="mn-input file-input"
          data-test="money-file-input"
          @change="onFile"
        />
        <input
          v-model="password"
          type="password"
          class="mn-input"
          placeholder=".mny password"
          autocomplete="off"
          data-test="money-password-input"
          @input="onPassword"
        />
        <button
          :disabled="!selectedFile || !password || parsing || importStatus.imported"
          class="mn-btn mn-btn--accent"
          data-test="money-parse-button"
          @click="onParse"
        >
          <Upload :size="16" aria-hidden="true" />
          {{ parsing ? 'Analysing…' : 'Analyse file' }}
        </button>
      </div>

      <p v-if="error" class="mn-error" data-test="money-import-error">{{ error }}</p>

      <!-- Read-only preview: automatic account mapping + per-account counts -->
      <template v-if="preview && !summary">
        <section class="mn-card preview" data-test="money-preview">
          <h2 class="mn-section-title">Accounts ({{ preview.accounts.length }})</h2>
          <p class="hint">
            Each Money account will reuse an app account of the same name, or be created
            new. No manual mapping needed.
          </p>
          <ul class="account-list" data-test="money-account-list">
            <li
              v-for="account in preview.accounts"
              :key="account.name"
              :data-test="`money-account-${account.name}`"
            >
              <span class="account-name">{{ account.name }}</span>
              <span
                class="badge"
                :class="account.reused_account_id != null ? 'reuse' : 'create'"
              >
                {{
                  account.reused_account_id != null ? 'Reuse existing' : 'Create new'
                }}
              </span>
              <span class="counts">
                {{ pluralize(account.bill_count, 'bill') }} ·
                {{ pluralize(account.deposit_count, 'deposit') }} ·
                {{ pluralize(account.posting_count, 'ledger entry', 'ledger entries') }}
              </span>
            </li>
          </ul>

          <h2 class="mn-section-title">Labels</h2>
          <p class="hint" data-test="money-label-hint">
            Native categories become Parent-Child labels. Parent-only categories use
            their own name. Existing matching labels are reused; missing categories stay
            unlabelled. Category choices take precedence over classifications. Leave a
            field blank to skip that source.
          </p>
          <p v-if="preview.label_conflicts?.length" class="mn-error">
            Some categories have extra levels or produce the same label name. Choose a
            label for each flagged source, or leave it blank, then confirm each choice.
            Confirming the same name explicitly merges those categories.
          </p>
          <ul class="label-list" data-test="money-label-list">
            <li v-for="source in preview.label_sources ?? []" :key="source">
              <label>
                {{ source }}
                <input
                  v-model="labelNames[source]"
                  class="mn-input"
                  :aria-label="`Label for ${source}`"
                  @input="onLabelInput(source)"
                />
              </label>
              <label v-if="preview.label_conflicts?.includes(source)">
                <input v-model="confirmed[source]" type="checkbox" />
                Confirm this choice
              </label>
            </li>
          </ul>

          <h2 class="mn-section-title">
            Schedule —
            {{ pluralize(preview.bill_count, 'bill') }},
            {{ pluralize(preview.deposit_count, 'deposit') }},
            {{ pluralize(preview.register_count, 'ledger entry', 'ledger entries') }} to
            import
          </h2>
          <ul class="series-list" data-test="money-series-list">
            <li v-for="(series, idx) in preview.series" :key="`${series.payee}-${idx}`">
              <span class="kind" :class="series.kind">
                {{ series.kind === 'bill' ? 'Bill' : 'Deposit' }}
              </span>
              <span class="payee">{{ series.payee }}</span>
              <span class="amount">{{ formatMoney(parseAmount(series.amount)) }}</span>
              <span class="meta">
                {{ series.frequency_label }}
                &middot; {{ series.next_due }}
                <span
                  v-if="series.long_unpaid"
                  class="long-unpaid"
                  title="Scheduled but unpaid for a long time"
                >
                  long unpaid
                </span>
              </span>
            </li>
          </ul>
        </section>

        <button
          :disabled="committing || unresolvedLabels || importStatus?.imported"
          class="mn-btn mn-btn--accent"
          data-test="money-import-button"
          @click="onCommit"
        >
          <Check :size="16" aria-hidden="true" />
          {{ committing ? 'Importing…' : 'Import' }}
        </button>
      </template>

      <!-- Post-commit summary -->
      <section v-if="summary" class="mn-card summary" data-test="money-summary">
        <h2 class="mn-section-title">Import complete</h2>
        <p class="done">
          {{ pluralize(summary.created_count, 'recurring schedule') }} imported ·
          {{
            pluralize(summary.ledger_entries_inserted, 'ledger entry', 'ledger entries')
          }}
          written across {{ summary.accounts.length }} account(s).
        </p>
        <ul class="account-list">
          <li v-for="account in summary.accounts" :key="account.money_account">
            <span class="account-name">{{ account.money_account }}</span>
            <span class="badge" :class="account.created ? 'create' : 'reuse'">
              {{ account.created ? 'Created' : 'Reused' }}
            </span>
            <span class="counts">
              {{ pluralize(account.created_count, 'recurring schedule') }} ·
              {{
                pluralize(
                  account.ledger_inserted_count,
                  'ledger entry',
                  'ledger entries',
                )
              }}
            </span>
          </li>
        </ul>
        <RouterLink to="/bills" class="mn-btn" data-test="money-summary-bills">
          View Bills
        </RouterLink>
      </section>
    </div>
  </section>
</template>

<style scoped>
.import-money-view {
  padding: 0;
}
.import-money-body {
  max-width: 760px;
}
.choose {
  display: flex;
  gap: 8px;
  margin-bottom: 12px;
}
.file-input {
  min-width: 220px;
}
.preview {
  margin-top: 8px;
}
.hint {
  color: var(--color-text-muted);
  font-size: 13px;
  margin: 0 0 8px;
}
.conflicts {
  margin: 0 0 16px;
}
.conflicts-title {
  font-size: 13px;
  font-weight: 600;
  margin: 0 0 6px;
}
.conflict-list {
  list-style: none;
  margin: 0;
  padding: 0;
}
.conflict-list li {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 4px 0;
  font-size: 13px;
}
.account-list,
.series-list {
  list-style: none;
  margin: 0 0 16px;
  padding: 0;
}
.account-list li,
.series-list li {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 7px 0;
  border-bottom: 1px solid var(--color-border);
}
.account-name {
  font-weight: 600;
}
.badge {
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 999px;
}
.badge.reuse {
  background: var(--color-primary-tint);
  color: var(--color-primary);
}
.badge.create {
  background: var(--color-accent-tint, var(--color-primary-tint));
  color: var(--color-accent, var(--color-primary));
}
.counts {
  margin-left: auto;
  color: var(--color-text-muted);
  font-size: 13px;
}
.kind {
  font-size: 12px;
  text-transform: uppercase;
  width: 64px;
}
.kind.bill {
  color: var(--color-danger);
}
.kind.deposit {
  color: var(--color-primary);
}
.payee {
  font-weight: 600;
}
.amount {
  font-variant-numeric: tabular-nums;
}
.meta {
  margin-left: auto;
  color: var(--color-text-muted);
  font-size: 13px;
}
.long-unpaid {
  margin-left: 8px;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--color-warn, var(--color-primary-tint));
  font-size: 11px;
}
.label-list {
  max-height: 300px;
  overflow-y: auto;
  padding-left: 20px;
}
.label-list li {
  margin-bottom: 8px;
}
.series-list {
  max-height: 300px;
  overflow-y: auto;
}
.summary .done {
  color: var(--color-primary);
}
</style>
