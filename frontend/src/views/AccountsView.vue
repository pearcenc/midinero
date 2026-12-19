<script setup lang="ts">
import {
  CreditCard,
  Home,
  Landmark,
  PiggyBank,
  Plus,
  Trash2,
  Wallet,
} from '@lucide/vue'
import { onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { storeToRefs } from 'pinia'

import { useAccountsStore } from '@/stores/accounts'
import { useIdentityStore } from '@/stores/identity'
import type { Account, AccountKind } from '@/api/types'
import TitleBarActions from '@/components/TitleBarActions.vue'
import { formatBalance } from '@/utils/money'
import { READ_ONLY_TITLE } from '@/utils/readOnly'
import GridCells from '@/components/grid/GridCells'
import GridFrame from '@/components/grid/GridFrame.vue'
import GridHeaderCells from '@/components/grid/GridHeaderCells.vue'
import { useGridColumns } from '@/components/grid/useGridColumns'
import type { GridColumnDef } from '@/utils/gridColumns'

const store = useAccountsStore()
// Accounts, opening balances, and statement cycles are financial records, so
// every control that changes one is gated on `canWrite` (feature #0183). The
// handlers below re-check it so a keyboard or programmatic path cannot reach a
// write the UI has already hidden.
const identity = useIdentityStore()
const { accounts } = storeToRefs(store)
const error = ref<string | null>(null)

const name = ref('')
const kind = ref<AccountKind>('checking')

// Statement-cycle day-of-month options (1–31). Days 1–28 are exact; 29–31 map
// to the last day of the month in the forecast (so 31 = "month-end").
const CYCLE_DAYS = Array.from({ length: 31 }, (_, i) => i + 1)

// The table's columns (#0436); header and rows share their tracks.
const COLUMNS: GridColumnDef[] = [
  { id: 'name', label: 'Name', width: 160, minWidth: 100, flex: 1 },
  { id: 'kind', label: 'Type', width: 110, minWidth: 60 },
  { id: 'balance', label: 'Balance', width: 110, minWidth: 70 },
  { id: 'opening', label: 'Opening balance', width: 130, minWidth: 80 },
  {
    id: 'cycle',
    label: 'Statement cycle',
    width: 170,
    minWidth: 120,
    flex: 1,
    maxWidth: 200,
  },
  {
    id: 'actions',
    label: 'Actions',
    width: 90,
    minWidth: 90,
    alwaysShown: true,
    srOnlyLabel: true,
  },
]
const grid = useGridColumns('accounts', COLUMNS, {
  gap: 8,
  padding: 24,
})
const { columns, rowStyle } = grid

const kindLabel: Record<AccountKind, string> = {
  checking: 'Checking',
  savings: 'Savings',
  credit: 'Credit card',
  heloc: 'HELOC',
}

const kindIcon = (accountKind: AccountKind) =>
  accountKind === 'credit'
    ? CreditCard
    : accountKind === 'heloc'
      ? Home
      : accountKind === 'savings'
        ? PiggyBank
        : Landmark

async function load() {
  try {
    await store.load()
    error.value = null
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}

async function onCreate() {
  if (!identity.canWrite || !name.value.trim()) return
  try {
    await store.add({ name: name.value.trim(), kind: kind.value })
    name.value = ''
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}

async function onDelete(id: number) {
  if (!identity.canWrite) return
  if (!window.confirm('Delete this account and all of its data?')) return
  try {
    await store.remove(id)
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}

const openingDraft = ref<Record<number, string>>({})

async function onOpeningChange(account: Account, value: string) {
  if (!identity.canWrite) return
  const trimmed = value.trim()
  if (trimmed === '' || trimmed === account.opening_balance) return
  try {
    await store.update(account.id, { opening_balance: trimmed })
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}

// Persist a statement-cycle day-of-month change (PATCH updates + reloads, AC.2).
async function onCycleChange(
  account: Account,
  field: 'statement_close_day' | 'payment_due_day',
  value: string,
) {
  if (!identity.canWrite) return
  const next = value ? Number(value) : null
  if (next === (account[field] ?? null)) return
  try {
    await store.update(account.id, { [field]: next })
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}

onMounted(load)
</script>

<template>
  <section class="accounts-view">
    <header class="mn-title-bar">
      <h1 class="mn-page-title">
        <Wallet :size="18" aria-hidden="true" />
        Accounts
      </h1>
      <TitleBarActions />
    </header>

    <div class="accounts-body mn-page-body">
      <!-- Creating an account is a protected financial write: hidden, not
           disabled, for a read-only viewer (#0188). -->
      <form
        v-if="identity.canWrite"
        class="create-form"
        data-test="create-account-form"
        @submit.prevent="onCreate"
      >
        <input
          v-model="name"
          class="mn-input"
          placeholder="Account name"
          data-test="account-name"
          required
        />
        <select v-model="kind" class="mn-input" data-test="account-kind">
          <option value="checking">Checking</option>
          <option value="savings">Savings</option>
          <option value="credit">Credit card</option>
          <option value="heloc">HELOC</option>
        </select>
        <button type="submit" class="mn-btn mn-btn--accent" data-test="create-account">
          <Plus :size="16" aria-hidden="true" />
          Add account
        </button>
      </form>

      <p v-if="error" class="mn-error" data-test="accounts-error">{{ error }}</p>

      <GridFrame :grid="grid">
        <div class="account-table" data-test="accounts-table">
          <div class="aheader" :style="rowStyle">
            <GridHeaderCells :grid="grid" tag="span" />
          </div>

          <ul class="account-list">
            <li
              v-for="account in accounts"
              :key="account.id"
              class="account-row"
              :style="rowStyle"
            >
              <GridCells :columns="columns">
                <template #name>
                  <span class="acct-col acct-name">
                    <component
                      :is="kindIcon(account.kind)"
                      class="account-icon"
                      :size="16"
                      aria-hidden="true"
                    />
                    <RouterLink :to="`/accounts/${account.id}`" class="account-link">
                      {{ account.name }}
                    </RouterLink>
                  </span>
                </template>
                <template #kind>
                  <span class="acct-col acct-kind">{{ kindLabel[account.kind] }}</span>
                </template>
                <template #balance>
                  <span class="acct-col acct-balance">
                    {{
                      account.current_balance != null
                        ? formatBalance(account.current_balance)
                        : '—'
                    }}
                  </span>
                </template>
                <template #opening>
                  <span class="acct-col acct-opening">
                    <input
                      :id="`opening-${account.id}`"
                      class="mn-input opening-input"
                      data-test="opening-balance"
                      :value="openingDraft[account.id] ?? account.opening_balance"
                      type="text"
                      inputmode="decimal"
                      placeholder="0.00"
                      :disabled="!identity.canWrite"
                      :title="identity.canWrite ? undefined : READ_ONLY_TITLE"
                      @input="
                        openingDraft[account.id] = (
                          $event.target as HTMLInputElement
                        ).value
                      "
                      @blur="delete openingDraft[account.id]"
                      @change="
                        onOpeningChange(
                          account,
                          ($event.target as HTMLInputElement).value,
                        )
                      "
                    />
                  </span>
                </template>
                <template #cycle>
                  <span class="acct-col acct-cycle">
                    <template v-if="account.kind === 'credit'">
                      <label class="cycle-label">
                        Close
                        <select
                          class="mn-input cycle-input"
                          :data-test="`close-${account.id}`"
                          :value="account.statement_close_day ?? ''"
                          :disabled="!identity.canWrite"
                          :title="identity.canWrite ? undefined : READ_ONLY_TITLE"
                          @change="
                            onCycleChange(
                              account,
                              'statement_close_day',
                              ($event.target as HTMLSelectElement).value,
                            )
                          "
                        >
                          <option value="">—</option>
                          <option v-for="d in CYCLE_DAYS" :key="d" :value="d">
                            {{ d }}
                          </option>
                        </select>
                      </label>
                      <label class="cycle-label">
                        Due
                        <select
                          class="mn-input cycle-input"
                          :data-test="`due-${account.id}`"
                          :value="account.payment_due_day ?? ''"
                          :disabled="!identity.canWrite"
                          :title="identity.canWrite ? undefined : READ_ONLY_TITLE"
                          @change="
                            onCycleChange(
                              account,
                              'payment_due_day',
                              ($event.target as HTMLSelectElement).value,
                            )
                          "
                        >
                          <option value="">—</option>
                          <option v-for="d in CYCLE_DAYS" :key="d" :value="d">
                            {{ d }}
                          </option>
                        </select>
                      </label>
                    </template>
                    <template v-else>—</template>
                  </span>
                </template>
                <template #actions>
                  <span class="acct-col acct-actions">
                    <button
                      v-if="identity.canWrite"
                      class="mn-btn mn-btn--danger mn-btn--sm"
                      data-test="delete-account"
                      @click="onDelete(account.id)"
                    >
                      <Trash2 :size="14" aria-hidden="true" />
                      Delete
                    </button>
                  </span>
                </template>
              </GridCells>
            </li>
          </ul>
        </div>
      </GridFrame>
    </div>
  </section>
</template>

<style scoped>
.accounts-view {
  padding: 0;
}
.create-form {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 16px;
}
/* Header and rows share the column model's tracks (bound inline), and scroll
   sideways together when the columns are wider than the table (#0436). */
.account-table {
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  overflow-x: auto;
}
.aheader,
.account-row {
  display: grid;
  align-items: center;
  gap: 8px;
}
.aheader {
  padding: 8px 12px;
  background: var(--color-surface);
  border-bottom: 1px solid var(--color-border);
  white-space: nowrap;
  font-size: 12px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--color-text-muted);
}
.account-list {
  list-style: none;
  margin: 0;
  padding: 0;
}
.account-row {
  padding: 6px 12px;
  border-bottom: 1px solid var(--color-border);
}
.account-row:last-child {
  border-bottom: none;
}
/* Plain (non-virtualized) list: :nth-child parity is valid here. */
.account-row:nth-child(even) {
  background: var(--color-row-alt);
}
.acct-col {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.acct-name {
  display: flex;
  align-items: center;
  gap: 10px;
}
.account-icon {
  color: var(--color-primary);
  flex: 0 0 auto;
}
.account-link {
  text-decoration: none;
  color: var(--color-text);
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.acct-kind {
  color: var(--color-text-muted);
}
.acct-balance {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  text-align: right;
}
.acct-opening {
  text-align: right;
}
.acct-cycle {
  display: flex;
  gap: 6px;
  align-items: center;
}
.cycle-label {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-size: 11px;
  color: var(--color-text-muted);
}
/* Compact the shared select padding and arrow so a two-digit day fits (#0441);
   the selector must outrank `select.mn-input` in theme.css. */
.acct-cycle select.mn-input.cycle-input {
  width: calc(2ch + 34px);
  padding: 2px 20px 2px 8px;
  background-position:
    right 11px center,
    right 6px center;
}
.opening-input {
  width: 100%;
  box-sizing: border-box;
  text-align: right;
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
}
.acct-actions {
  text-align: right;
}
</style>
