<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import AppSidebar from '@/components/AppSidebar.vue'
import ChatPanel from '@/components/ChatPanel.vue'
import { useAccountsStore } from '@/stores/accounts'
import { useServerRefresh } from '@/stores/dataSync'
import { useGridLayoutsStore } from '@/stores/gridLayouts'
import { useIdentityStore } from '@/stores/identity'
import { useLabelsStore } from '@/stores/labels'
import { usePayeesStore } from '@/stores/payees'
import { useWorkflowHelpStore } from '@/stores/workflowHelp'
import { useChatStore } from '@/stores/chat'

const store = useAccountsStore()
const chatStore = useChatStore()
const route = useRoute()
const router = useRouter()
const grids = useGridLayoutsStore()
const identity = useIdentityStore()
const labels = useLabelsStore()
const payees = usePayeesStore()
const help = useWorkflowHelpStore()
useServerRefresh(() => store.load())
useServerRefresh(() => {
  if (labels.loaded) return labels.load()
})
useServerRefresh(() => {
  if (payees.loaded) return payees.load()
})
useServerRefresh(
  () => grids.load(),
  'database',
  () => grids.writing,
  grids.readRevision,
)
useServerRefresh(() => identity.load(), 'connection')
useServerRefresh(() => chatStore.loadSessions(true), 'any')
useServerRefresh(
  () => {
    if (help.loaded) return help.load(true)
  },
  'runtime',
  () => help.saving,
)
watch(
  () => chatStore.reportRequested,
  (request) => {
    if (request)
      void router.push({
        name: 'session-report',
        params: { sessionId: request.event.session_id },
        query: { revision: request.event.revision, render: request.sequence },
      })
  },
)

// The agent opens the reviewed import; the user still commits there (#0417).
watch(
  () => chatStore.importRequested,
  (request) => {
    if (request)
      void router.push({
        name: 'import',
        query: {
          session: request.session_id,
          upload: request.upload_id,
          name: request.name,
        },
      })
  },
)

const sidebarWidth = ref(260)

let dragging = false

function onDividerDown() {
  dragging = true
  const move = (ev: MouseEvent) => {
    if (!dragging) return
    const width = Math.min(Math.max(ev.clientX, 160), 480)
    sidebarWidth.value = width
  }
  const up = () => {
    dragging = false
    window.removeEventListener('mousemove', move)
    window.removeEventListener('mouseup', up)
  }
  window.addEventListener('mousemove', move)
  window.addEventListener('mouseup', up)
}

// --- Resizable chat panel (feature #0054) --------------------------------
// The chat panel is a percentage of the shell, draggable via its own vertical
// divider. The chosen width (clamped %) is persisted so it survives reloads.

const CHAT_WIDTH_KEY = 'midinero.chatPanelWidth'
const MIN_CHAT_WIDTH = 20
const MAX_CHAT_WIDTH = 50
const DEFAULT_CHAT_WIDTH = 30

function readChatWidth(): number {
  try {
    const raw = Number(localStorage.getItem(CHAT_WIDTH_KEY))
    if (Number.isFinite(raw) && raw > 0) {
      return Math.min(MAX_CHAT_WIDTH, Math.max(MIN_CHAT_WIDTH, raw))
    }
  } catch {
    // storage unavailable — fall through to the default
  }
  return DEFAULT_CHAT_WIDTH
}

const chatWidth = ref(readChatWidth())

// The container's inline width/flex-basis follows chatWidth while open; when
// closed we bind nothing so the base CSS (`flex: 0 0 0; width: 0`) collapses it.
const chatPanelStyle = computed(() =>
  chatStore.open
    ? { width: `${chatWidth.value}%`, flexBasis: `${chatWidth.value}%` }
    : {},
)

let chatDragging = false

function onChatDividerDown(event: MouseEvent) {
  event.preventDefault()
  chatDragging = true
  const move = (ev: MouseEvent) => {
    if (!chatDragging) return
    // The divider is flush with the panel's left edge, so dragging it left
    // widens the panel: pct = (viewport width - pointer x) / viewport width.
    const pct = ((window.innerWidth - ev.clientX) / window.innerWidth) * 100
    chatWidth.value = Math.min(MAX_CHAT_WIDTH, Math.max(MIN_CHAT_WIDTH, pct))
  }
  const up = () => {
    chatDragging = false
    window.removeEventListener('mousemove', move)
    window.removeEventListener('mouseup', up)
    try {
      localStorage.setItem(CHAT_WIDTH_KEY, String(chatWidth.value))
    } catch {
      // ignore persistence failures
    }
  }
  window.addEventListener('mousemove', move)
  window.addEventListener('mouseup', up)
}

// Catch server-side drift on navigation: accounts are server-backed and can
// change outside this client (e.g. an import committing in another tab), so
// re-fetch the shared store whenever the route moves. `load()` is cheap and
// makes the sidebar's reactive list reflect reality between client mutations.
watch(
  () => route.fullPath,
  () => {
    void store.load()
  },
)
</script>

<template>
  <div class="app-shell">
    <div class="app-sidebar" :style="{ width: sidebarWidth + 'px' }">
      <AppSidebar data-test="sidebar" />
    </div>
    <div
      class="vertical-divider"
      role="separator"
      data-test="vertical-divider"
      @mousedown="onDividerDown"
    />
    <main class="app-main" data-test="main">
      <router-view />
    </main>
    <div
      v-if="chatStore.open"
      class="chat-divider"
      role="separator"
      data-test="chat-divider"
      @mousedown="onChatDividerDown"
    />
    <div
      class="chat-panel-container"
      :class="{ open: chatStore.open }"
      :style="chatPanelStyle"
      data-test="chat-panel-container"
    >
      <ChatPanel />
    </div>
  </div>
</template>

<style scoped>
.app-shell {
  display: flex;
  height: 100vh;
  overflow: hidden;
}
.app-sidebar {
  flex: 0 0 auto;
  height: 100%;
}
.vertical-divider {
  flex: 0 0 4px;
  cursor: col-resize;
  background: var(--color-border);
}
/* Divider between the main content and the chat panel (feature #0054) — the
   same draggable seam as the sidebar divider, only shown while chat is open. */
.chat-divider {
  flex: 0 0 4px;
  cursor: col-resize;
  background: var(--color-border);
  height: 100%;
}
.app-main {
  flex: 1 1 auto;
  height: 100%;
  overflow: auto;
}
/* The chat slide-out panel is the third in-flow column of the app shell: it
   collapses to 0 width (overflow hidden) when closed so it frees space for
   `main`, and slides to 30% of the shell width when open. Slide-out = width
   transition. */
.chat-panel-container {
  flex: 0 0 0;
  width: 0;
  height: 100%;
  overflow: hidden;
  opacity: 0;
  transition:
    width 0.25s ease,
    flex-basis 0.25s ease,
    opacity 0.2s ease;
}
.chat-panel-container.open {
  flex: 0 0 30%;
  width: 30%;
  opacity: 1;
}
</style>
