<script setup lang="ts">
import { Check, Upload } from '@lucide/vue'
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { storeToRefs } from 'pinia'

import { listIdentifiers } from '@/api/accounts'
import { commitImport, parseImport } from '@/api/import'
import type { ChatUploadSource, ImportSource } from '@/api/import'
import { useAccountsStore } from '@/stores/accounts'
import type { AccountKind, ImportPreview } from '@/api/types'
import TitleBarActions from '@/components/TitleBarActions.vue'
import { formatMoney, parseAmount } from '@/utils/money'
import { useIdentityStore } from '@/stores/identity'

const identity = useIdentityStore()

const router = useRouter()
const route = useRoute()
const store = useAccountsStore()
const { accounts } = storeToRefs(store)

const selectedFile = ref<File | null>(null)
/** A statement handed over from the chat's Import action (#0417). */
const chatUpload = ref<(ChatUploadSource & { name: string }) | null>(null)
const source = computed<ImportSource | null>(() => {
  if (selectedFile.value) return selectedFile.value
  if (!chatUpload.value) return null
  const { chatSessionId, uploadId } = chatUpload.value
  return { chatSessionId, uploadId }
})
const preview = ref<ImportPreview | null>(null)

const targetAccountId = ref<number | null>(null)
const newAccountName = ref('')
const createNew = ref(false)

const error = ref<string | null>(null)
const parsing = ref(false)
const committing = ref(false)

// Account type for the account created during a first import. Always derived
// from the parsed statement (the file — not the user — determines the type),
// and shown as a read-only confirmation so it can't be chosen wrong. The
// backend resolves it, including the HELOC case a bank-container
// `ACCTTYPE=CREDITLINE` statement describes (story #0177).
const accountKindLabel: Record<AccountKind, string> = {
  checking: 'Checking',
  savings: 'Savings',
  credit: 'Credit card',
  heloc: 'HELOC',
}

const newAccountKind = computed<AccountKind>(
  () => preview.value?.account_kind ?? 'checking',
)

// The account kinds a parsed statement may be imported into. Mirrors the
// backend's authoritative rule; the client check exists to fail fast with a
// readable message rather than to be the gate.
const ACCEPTED_KINDS: Record<ImportPreview['source_kind'], AccountKind[]> = {
  bank: ['checking', 'savings'],
  credit: ['credit'],
  heloc: ['heloc'],
}

const MISROUTE_MESSAGE: Record<ImportPreview['source_kind'], string> = {
  bank: 'This is a bank statement — import it into a Checking or Savings account.',
  credit: 'This is a credit-card statement — import it into a Credit card account.',
  heloc: 'This is a credit-line statement — import it into a HELOC account.',
}

/**
 * Resolved name of the account a bound source is auto-routed to, or a readable
 * fallback if the account isn't in the store yet (see issue #0024). Null when
 * there is no binding. Used for the informative, non-editable readout.
 */
const boundAccountName = computed(() => {
  const id = preview.value?.bound_account_id
  if (id == null) return null
  return accounts.value.find((a) => a.id === id)?.name ?? `account #${id}`
})

async function loadAccounts() {
  await store.load()
}

function onFile(event: Event) {
  const input = event.target as HTMLInputElement
  selectedFile.value = input.files?.[0] ?? null
  chatUpload.value = null
  preview.value = null
  error.value = null
}

async function onParse() {
  if (!identity.canWrite) return
  const file = source.value
  if (!file) return
  parsing.value = true
  error.value = null
  try {
    preview.value = await parseImport(file)
    // Auto-route to the already-bound account when the identifiers are known.
    if (preview.value.bound_account_id != null) {
      targetAccountId.value = preview.value.bound_account_id
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    parsing.value = false
  }
}

async function onCommit() {
  if (!identity.canWrite) return
  const file = source.value
  if (!file || !preview.value) return
  committing.value = true
  error.value = null
  try {
    let accountId = targetAccountId.value
    if (accountId == null && createNew.value) {
      const created = await store.add({
        name: newAccountName.value.trim(),
        kind: newAccountKind.value,
      })
      accountId = created.id
    }
    if (accountId == null) {
      error.value = 'Choose an account (or create a new one) first.'
      return
    }
    // Guard against misrouting: each source family has exactly one set of
    // account kinds it belongs in, so a card statement can never be mislabeled
    // as a bank account and a HELOC's draws never land in checking, where
    // their signs would read backwards.
    const target = accounts.value.find((a) => a.id === accountId)
    const sourceKind = preview.value.source_kind
    if (target && !ACCEPTED_KINDS[sourceKind].includes(target.kind)) {
      error.value = MISROUTE_MESSAGE[sourceKind]
      return
    }
    // Guard against bundling two different sources into one account: an
    // account is bound to exactly one card/bank. If the chosen existing
    // account is already linked to a source other than this file, refuse
    // rather than silently merging them (which corrupts the opening balance).
    const sourceAcct = preview.value.identifiers.account_number
    if (target && !createNew.value && sourceAcct != null) {
      const bound = await listIdentifiers(accountId)
      const matchesSource = bound.some((id) => id.account_number === sourceAcct)
      if (bound.length > 0 && !matchesSource) {
        error.value =
          'This account is already linked to a different card or bank. ' +
          'Import this file into a new account instead.'
        return
      }
    }
    // Commit the import, then refresh the shared store (the sidebar reads it)
    // and jump to the account's ledger where the imported rows are visible.
    await commitImport(file, accountId)
    await store.load()
    await router.push(`/accounts/${accountId}`)
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    committing.value = false
  }
}

function chatUploadFromQuery(): (ChatUploadSource & { name: string }) | null {
  const chatSessionId = Number(route?.query.session)
  const uploadId = Number(route?.query.upload)
  if (!Number.isInteger(chatSessionId) || !Number.isInteger(uploadId)) return null
  if (chatSessionId <= 0 || uploadId <= 0) return null
  const name = typeof route.query.name === 'string' ? route.query.name : 'statement'
  return { chatSessionId, uploadId, name }
}

onMounted(async () => {
  try {
    await loadAccounts()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
  chatUpload.value = chatUploadFromQuery()
  if (chatUpload.value) await onParse()
})

// The agent can open another statement while this page is showing (#0417).
watch(
  () => [route?.query.session, route?.query.upload],
  async () => {
    const next = chatUploadFromQuery()
    if (!next) return
    selectedFile.value = null
    preview.value = null
    error.value = null
    chatUpload.value = next
    await onParse()
  },
)
</script>

<template>
  <section class="import-view">
    <header class="mn-title-bar">
      <h1 class="mn-page-title">
        <Upload :size="18" aria-hidden="true" />
        Import
      </h1>
      <TitleBarActions />
    </header>

    <div class="import-body mn-page-body">
      <!-- Importing writes ledger entries and accounts, so the whole flow is
           absent for a read-only viewer (#0188) rather than failing at commit. -->
      <p v-if="!identity.canWrite" class="muted" data-test="import-read-only">
        Importing is unavailable in this read-only view.
      </p>

      <section v-if="identity.canWrite" class="mn-card qfx" data-test="qfx-import">
        <h2 class="mn-section-title">Bank or credit-card statement (QFX)</h2>
        <input
          type="file"
          accept=".qfx,.ofx"
          class="mn-input file-input"
          data-test="file-input"
          @change="onFile"
        />
        <p v-if="chatUpload" class="chat-source" data-test="chat-upload-source">
          From the chat: <strong>{{ chatUpload.name }}</strong>
        </p>
        <button
          :disabled="!source || parsing"
          class="mn-btn mn-btn--accent"
          data-test="parse-button"
          @click="onParse"
        >
          <Upload :size="16" aria-hidden="true" />
          {{ parsing ? 'Reading…' : 'Read file' }}
        </button>

        <p v-if="error" class="mn-error" data-test="import-error">{{ error }}</p>

        <template v-if="preview">
          <section class="mn-card preview" data-test="preview">
            <h2 class="mn-section-title">Detected source</h2>
            <dl>
              <dt>Kind</dt>
              <dd>{{ preview.kind }}</dd>
              <dt>Routing</dt>
              <dd>{{ preview.identifiers.routing_number ?? '—' }}</dd>
              <dt>Account</dt>
              <dd>{{ preview.identifiers.account_number ?? '—' }}</dd>
            </dl>
            <p
              v-if="preview.repeat_warning"
              class="repeat-warning"
              data-test="repeat-warning"
            >
              {{ preview.repeat_warning }}
            </p>
            <p v-if="preview.bound_account_id != null" class="bound" data-test="bound">
              Already routed to {{ boundAccountName }}.
            </p>

            <h2 class="mn-section-title">
              Transactions ({{ preview.transaction_count }})
            </h2>
            <p class="total">
              Total {{ formatMoney(parseAmount(preview.total_amount)) }}
            </p>
            <ul class="txn-preview" data-test="txn-preview">
              <li v-for="(txn, idx) in preview.transactions.slice(0, 20)" :key="idx">
                <span class="date">{{ txn.date }}</span>
                <span class="name">{{ txn.name }}</span>
                <span class="amount">{{ formatMoney(parseAmount(txn.amount)) }}</span>
              </li>
            </ul>
          </section>

          <section class="mn-card target" data-test="target">
            <h2 class="mn-section-title">Import into</h2>
            <template v-if="preview.bound_account_id != null">
              <p class="bound-readout" data-test="bound-account">
                Importing into <strong>{{ boundAccountName }}</strong>
              </p>
            </template>
            <template v-else>
              <label>
                <input
                  v-model="createNew"
                  type="checkbox"
                  data-test="create-new-toggle"
                />
                Create a new account
              </label>
              <template v-if="createNew">
                <input
                  v-model="newAccountName"
                  class="mn-input"
                  placeholder="New account name"
                  data-test="new-account-name"
                />
                <p class="kind-readout" data-test="new-account-kind-readout">
                  Will be created as a
                  <strong>{{ accountKindLabel[newAccountKind] }}</strong> account
                </p>
              </template>
              <template v-else>
                <select
                  v-model="targetAccountId"
                  class="mn-input"
                  data-test="target-account"
                >
                  <option :value="null" disabled>Choose an account…</option>
                  <option
                    v-for="account in accounts"
                    :key="account.id"
                    :value="account.id"
                  >
                    {{ account.name }}
                  </option>
                </select>
              </template>
            </template>
            <button
              :disabled="committing"
              class="mn-btn mn-btn--accent"
              data-test="commit-button"
              @click="onCommit"
            >
              <Check :size="16" aria-hidden="true" />
              {{ committing ? 'Importing…' : 'Import' }}
            </button>
          </section>
        </template>
      </section>
    </div>
  </section>
</template>

<style scoped>
.import-view {
  padding: 0;
}
.import-body {
  max-width: 1240px;
}
.qfx {
  max-width: 720px;
}
.file-input {
  max-width: 340px;
  margin-right: 8px;
}
.preview dl {
  display: grid;
  grid-template-columns: 90px 1fr;
}
.bound {
  color: var(--color-primary);
}
.bound-readout {
  margin: 0 0 8px;
  color: var(--color-text-muted);
}
.bound-readout strong {
  color: var(--color-primary);
}
.txn-preview {
  list-style: none;
  margin: 0;
  padding: 0;
  max-height: 240px;
  overflow-y: auto;
}
.txn-preview li {
  display: flex;
  gap: 12px;
  padding: 6px 0;
  border-bottom: 1px solid var(--color-border);
}
.amount {
  margin-left: auto;
  font-variant-numeric: tabular-nums;
}
.target {
  margin-top: 16px;
}
.target .mn-input {
  margin-right: 8px;
}
.kind-readout {
  margin: 4px 0 8px;
  color: var(--color-text-muted);
}
.kind-readout strong {
  color: var(--color-primary);
}
.repeat-warning {
  color: var(--color-danger);
}
.chat-source {
  margin: 0 0 8px;
}
</style>
