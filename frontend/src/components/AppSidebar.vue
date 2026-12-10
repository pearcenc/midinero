<script setup lang="ts">
import {
  CreditCard,
  ChartBar,
  Home,
  Landmark,
  LineChart,
  MessageCircle,
  PiggyBank,
  Plus,
  Receipt,
  Search,
  Settings,
  Trash2,
  Upload,
  Wallet,
} from '@lucide/vue'
import { computed, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { storeToRefs } from 'pinia'

import { useAccountsStore } from '@/stores/accounts'
import { useChatStore } from '@/stores/chat'
import MaskToggle from '@/components/MaskToggle.vue'
import type { Account, ChatSession } from '@/api/types'
import { formatMoney, parseAmount } from '@/utils/money'

const store = useAccountsStore()
const chatStore = useChatStore()
const { accounts } = storeToRefs(store)
const { sessions: chatSessions } = storeToRefs(chatStore)
const error = ref<string | null>(null)

const checkingSavings = computed(() =>
  accounts.value.filter((a) => a.kind === 'checking' || a.kind === 'savings'),
)
const creditCards = computed(() => accounts.value.filter((a) => a.kind === 'credit'))
// A HELOC is a revolving debt facility, not a card and not a bank account, so
// it gets its own group. Its balance hint is the same signed value as a card's:
// money owed reads negative (feature #0175).
const helocs = computed(() => accounts.value.filter((a) => a.kind === 'heloc'))
const recentChatSessions = computed(() =>
  [...chatSessions.value]
    .sort((a, b) => b.updated_at.localeCompare(a.updated_at) || b.id - a.id)
    .slice(0, 6),
)

const balanceHint = (account: Account): string =>
  account.current_balance != null
    ? formatMoney(parseAmount(account.current_balance))
    : '—'

async function newChatSession(): Promise<void> {
  await chatStore.createNewSession()
}

async function deleteChatSession(session: ChatSession): Promise<void> {
  await chatStore.removeSession(session.id)
}

/** Open the chat panel at the most recent session, or at a specific one. */
function openChat(sessionId?: number): void {
  chatStore.openChat(sessionId)
}

onMounted(async () => {
  try {
    await store.load()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
  try {
    await chatStore.loadSessions()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
})
</script>

<template>
  <aside class="sidebar">
    <div class="brand-row">
      <RouterLink class="brand" to="/accounts" data-test="brand">
        <Landmark class="brand-icon" :size="18" aria-hidden="true" />
        <span>midinero</span>
      </RouterLink>
      <div class="brand-actions">
        <MaskToggle />
        <RouterLink
          to="/settings"
          data-test="nav-settings"
          class="settings-link"
          title="Settings"
          aria-label="Settings"
        >
          <Settings :size="18" aria-hidden="true" />
        </RouterLink>
      </div>
    </div>

    <nav class="nav">
      <RouterLink to="/accounts" data-test="nav-accounts" class="nav-link">
        <Wallet :size="16" aria-hidden="true" />
        <span>Accounts</span>
      </RouterLink>
      <RouterLink to="/bills" data-test="nav-bills" class="nav-link">
        <Receipt :size="16" aria-hidden="true" />
        <span>Bills &amp; Deposits</span>
      </RouterLink>
      <RouterLink to="/budget" data-test="nav-budget" class="nav-link"
        ><ChartBar :size="16" aria-hidden="true" /><span>Budget</span></RouterLink
      >
      <RouterLink to="/forecast" data-test="nav-forecast" class="nav-link">
        <LineChart :size="16" aria-hidden="true" />
        <span>Forecast</span>
      </RouterLink>
      <RouterLink to="/ledger/search" data-test="nav-search" class="nav-link">
        <Search :size="16" aria-hidden="true" />
        <span>Search</span>
      </RouterLink>
      <RouterLink to="/import" data-test="nav-import" class="nav-link">
        <Upload :size="16" aria-hidden="true" />
        <span>Import</span>
      </RouterLink>
      <RouterLink to="/chat-history" class="nav-link" data-test="nav-chat">
        <MessageCircle :size="16" aria-hidden="true" />
        <span>Chat History</span>
      </RouterLink>
    </nav>

    <p v-if="error" class="mn-error" data-test="sidebar-error">{{ error }}</p>

    <section class="group" data-test="group-checking">
      <h3><PiggyBank :size="13" aria-hidden="true" /> Checking &amp; Savings</h3>
      <ul>
        <li v-for="account in checkingSavings" :key="account.id">
          <RouterLink :to="`/accounts/${account.id}`" class="account account-link">
            <span class="account-name">{{ account.name }}</span>
            <span class="balance">{{ balanceHint(account) }}</span>
          </RouterLink>
        </li>
      </ul>
    </section>

    <section class="group" data-test="group-credit">
      <h3><CreditCard :size="13" aria-hidden="true" /> Credit Cards</h3>
      <ul>
        <li v-for="account in creditCards" :key="account.id">
          <RouterLink :to="`/accounts/${account.id}`" class="account account-link">
            <span class="account-name">{{ account.name }}</span>
            <span class="balance">{{ balanceHint(account) }}</span>
          </RouterLink>
        </li>
      </ul>
    </section>

    <section v-if="helocs.length" class="group" data-test="group-heloc">
      <h3><Home :size="13" aria-hidden="true" /> Home Equity</h3>
      <ul>
        <li v-for="account in helocs" :key="account.id">
          <RouterLink :to="`/accounts/${account.id}`" class="account account-link">
            <span class="account-name">{{ account.name }}</span>
            <span class="balance">{{ balanceHint(account) }}</span>
          </RouterLink>
        </li>
      </ul>
    </section>

    <section class="group" data-test="group-chats">
      <h3>
        <MessageCircle :size="13" aria-hidden="true" /> Chats
        <button
          class="icon-btn"
          title="New chat session"
          aria-label="New chat session"
          data-test="new-chat"
          @click="newChatSession"
        >
          <Plus :size="13" aria-hidden="true" />
        </button>
      </h3>
      <ul>
        <li v-for="session in recentChatSessions" :key="session.id">
          <div class="chat-row">
            <button
              class="account chat-link"
              :data-test="`chat-session-${session.id}`"
              @click="openChat(session.id)"
            >
              <span class="account-name">{{ session.title || 'Untitled' }}</span>
            </button>
            <button
              class="icon-btn"
              title="Delete chat session"
              aria-label="Delete chat session"
              :data-test="`delete-chat-${session.id}`"
              @click="deleteChatSession(session)"
            >
              <Trash2 :size="13" aria-hidden="true" />
            </button>
          </div>
        </li>
      </ul>
    </section>
  </aside>
</template>

<style scoped>
.sidebar {
  height: 100%;
  overflow-y: auto;
  padding: 16px;
  border-right: 1px solid var(--color-border);
  background: var(--color-surface);
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
}
.brand-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.brand-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}
.settings-link {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 6px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  color: var(--color-text-muted);
  flex-shrink: 0;
}
.settings-link:hover,
.settings-link.router-link-active {
  background: var(--color-primary-tint);
  color: var(--color-primary);
}
.settings-link.router-link-active {
  border-color: var(--color-accent);
}
.brand {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  font-size: 18px;
  font-weight: 600;
  color: var(--color-primary-strong);
  text-decoration: none;
}
.brand-icon {
  color: var(--color-accent);
}
.nav {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin: 8px 0;
}
.nav-link {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  font-size: 13px;
  border-radius: var(--radius-md);
  color: var(--color-text);
  text-decoration: none;
  border-left: 3px solid transparent;
}
.nav-link:hover {
  background: var(--color-bg);
}
.nav-link.router-link-active,
.nav-link.router-link-exact-active {
  background: var(--color-primary-tint);
  color: var(--color-primary);
  border-left-color: var(--color-accent);
  font-weight: 600;
}
.account {
  color: var(--color-text);
  text-decoration: none;
}
.group h3 {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 12px 0 6px;
  font-size: 12px;
  text-transform: uppercase;
  color: var(--color-text-muted);
}
.group ul {
  list-style: none;
  margin: 0;
  padding: 0;
}
.group li {
  margin-bottom: 4px;
}
.account {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border-radius: var(--radius-pill, 999px);
  border: 1px solid var(--color-border);
  background: var(--color-bg);
}
.account:hover {
  border-color: var(--color-accent);
}
/* Selected/current account pill: the tinted background + primary foreground,
   mirroring the sidebar nav active state. Vue Router applies
   router-link-active when this account's page is open. */
.account.router-link-active,
.account.router-link-exact-active {
  background: var(--color-primary-tint);
  border-color: var(--color-primary);
  color: var(--color-primary);
  font-weight: 600;
}
/* Account rows: no pill — the same name/balance alignment over one full-width
   underline that sits just under the text. Text and line share one blue,
   darker and bold when the account is open; on hover the text brightens and
   the line turns orange. */
.group li:has(> .account-link) {
  margin-bottom: 10px;
}
.account.account-link {
  --account-link-color: var(--color-row-selected);
  padding: 2px 2px 0;
  line-height: 1.1;
  border: none;
  border-bottom: 1px solid var(--account-link-color);
  border-radius: 0;
  background: transparent;
  color: var(--account-link-color);
  transition:
    color 0.12s ease,
    border-color 0.12s ease;
}
.account.account-link:hover {
  --account-link-color: var(--color-primary);
}
.account.account-link.router-link-active,
.account.account-link.router-link-exact-active {
  --account-link-color: var(--color-primary-strong);
  background: transparent;
}
/* Hovering any account row, open or not, turns its underline orange. */
.account.account-link:hover {
  border-bottom-color: var(--color-accent);
}
.account-name,
.balance {
  font-size: 65%;
}
.account-link .account-name,
.account-link .balance {
  font-size: 71.5%;
}
.balance {
  font-variant-numeric: tabular-nums;
}
.group h3 {
  gap: 6px;
}
.icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  margin-left: auto;
  padding: 0;
  border: none;
  background: transparent;
  color: var(--color-text-muted);
  cursor: pointer;
  border-radius: var(--radius-sm, 4px);
}
.icon-btn:hover {
  background: var(--color-bg);
  color: var(--color-text);
}
.chat-row {
  display: flex;
  align-items: center;
  gap: 4px;
}
.chat-link {
  flex: 1;
  min-width: 0;
  justify-content: flex-start;
}
.chat-link .account-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* Chat rows are now buttons (they open the slide-out panel, #0054) rather than
   RouterLinks; reset button defaults so they render like the old links. */
button.nav-link {
  border: none;
  background: transparent;
  cursor: pointer;
  text-align: left;
  width: 100%;
  font: inherit;
}
button.account.chat-link {
  flex: 1;
  min-width: 0;
  justify-content: flex-start;
  cursor: pointer;
  font: inherit;
  text-align: left;
}
</style>
