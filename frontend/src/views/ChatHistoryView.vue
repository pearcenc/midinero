<script setup lang="ts">
import { MessageCircle, Plus } from '@lucide/vue'
import { useRouter } from 'vue-router'
import { computed, onMounted } from 'vue'
import { storeToRefs } from 'pinia'

import TitleBarActions from '@/components/TitleBarActions.vue'
import { useChatStore } from '@/stores/chat'
import GridCells from '@/components/grid/GridCells'
import GridFrame from '@/components/grid/GridFrame.vue'
import GridHeaderCells from '@/components/grid/GridHeaderCells.vue'
import { useGridColumns } from '@/components/grid/useGridColumns'
import type { GridColumnDef } from '@/utils/gridColumns'

// The table's columns (#0436): a table drawn as grid rows, so its header and
// rows share one track list and scroll sideways together.
const COLUMNS: GridColumnDef[] = [
  { id: 'chat', label: 'Chat', width: 240, minWidth: 100, flex: 1 },
  { id: 'messages', label: 'Messages', width: 96, minWidth: 64, align: 'end' },
  { id: 'created', label: 'Created', width: 190, minWidth: 90 },
  { id: 'updated', label: 'Last activity', width: 190, minWidth: 90 },
  { id: 'search', label: 'Web search', width: 120, minWidth: 70 },
  { id: 'tools', label: 'Data access', width: 120, minWidth: 70 },
  { id: 'report', label: 'Report', width: 110, minWidth: 80 },
]
const grid = useGridColumns('chat-history', COLUMNS, {
  gap: 0,
  padding: 0,
})
const { columns, minWidth, rowStyle } = grid

const chatStore = useChatStore()
const router = useRouter()
const { sessions, loading, error } = storeToRefs(chatStore)
const orderedSessions = computed(() =>
  [...sessions.value].sort(
    (left, right) =>
      right.updated_at.localeCompare(left.updated_at) || right.id - left.id,
  ),
)

function displayDate(value: string): string {
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString()
}

function openSession(id: number): void {
  chatStore.openChat(id)
}

async function createSession(): Promise<void> {
  await chatStore.createNewSession()
}

onMounted(() => {
  void chatStore.loadSessions()
})
</script>

<template>
  <section class="chat-history-view" data-test="chat-history-view">
    <header class="mn-title-bar">
      <h1 class="mn-page-title">
        <MessageCircle :size="18" aria-hidden="true" />
        Chat History
      </h1>
      <TitleBarActions />
    </header>

    <div class="chat-history-body mn-page-body">
      <div class="history-actions">
        <button
          type="button"
          class="mn-btn mn-btn--accent"
          data-test="new-history-chat"
          @click="createSession"
        >
          <Plus :size="16" aria-hidden="true" /> New chat
        </button>
      </div>

      <p v-if="error" class="mn-error" data-test="chat-history-error">{{ error }}</p>
      <p
        v-if="loading && !sessions.length"
        class="history-state"
        data-test="loading-history"
      >
        Loading chats…
      </p>
      <p v-else-if="!sessions.length" class="history-state" data-test="empty-history">
        No chat history yet.
      </p>
      <GridFrame v-else :grid="grid">
        <div class="history-table-wrap">
          <table
            class="history-table mn-grid-table"
            data-test="history-list"
            :style="{ minWidth: minWidth + 'px' }"
          >
            <thead>
              <tr :style="rowStyle">
                <GridHeaderCells :grid="grid" tag="th" />
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="session in orderedSessions"
                :key="session.id"
                :style="rowStyle"
              >
                <GridCells :columns="columns">
                  <template #chat>
                    <td>
                      <button
                        type="button"
                        class="history-link"
                        :data-test="`history-session-${session.id}`"
                        @click="openSession(session.id)"
                      >
                        {{ session.title || 'Untitled' }}
                      </button>
                    </td>
                  </template>
                  <template #messages>
                    <td class="num message-count">{{ session.message_count ?? 0 }}</td>
                  </template>
                  <template #created>
                    <td>{{ displayDate(session.created_at) }}</td>
                  </template>
                  <template #updated>
                    <td>{{ displayDate(session.updated_at) }}</td>
                  </template>
                  <template #search>
                    <td>
                      <span class="status" :class="{ enabled: session.search_enabled }">
                        {{ session.search_enabled ? 'On' : 'Off' }}
                      </span>
                    </td>
                  </template>
                  <template #tools>
                    <td>
                      <span class="status" :class="{ enabled: session.tools_enabled }">
                        {{ session.tools_enabled ? 'On' : 'Off' }}
                      </span>
                    </td>
                  </template>
                  <template #report>
                    <td>
                      <button
                        class="history-link"
                        :data-test="`history-report-${session.id}`"
                        @click="
                          router.push({
                            name: 'session-report',
                            params: { sessionId: session.id },
                          })
                        "
                      >
                        Open report
                      </button>
                    </td>
                  </template>
                </GridCells>
              </tr>
            </tbody>
          </table>
        </div>
      </GridFrame>
    </div>
  </section>
</template>

<style scoped>
.chat-history-view {
  display: flex;
  flex-direction: column;
  height: 100%;
  overflow: hidden;
}
.chat-history-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}
.history-actions {
  display: flex;
  justify-content: flex-end;
  margin-bottom: 12px;
}
.history-state {
  padding: 24px;
  color: var(--color-text-muted);
  text-align: center;
}
.history-table-wrap {
  overflow-x: auto;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
}
.history-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.history-table tr {
  align-items: center;
  border-bottom: 1px solid var(--color-border);
}
.history-table :deep(th) {
  padding: 8px 12px;
  color: var(--color-text-muted);
  font-size: 12px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  background: var(--color-surface);
}
.history-table td {
  min-width: 0;
  padding: 10px 12px;
  color: var(--color-text);
}
.history-table tbody tr:nth-child(even) {
  background: var(--color-row-alt);
}
.history-table tbody tr:last-child {
  border-bottom: 0;
}
.history-link {
  max-width: 32ch;
  padding: 0;
  overflow: hidden;
  color: var(--color-primary);
  font: inherit;
  font-weight: 600;
  text-align: left;
  text-overflow: ellipsis;
  white-space: nowrap;
  background: transparent;
  border: 0;
  cursor: pointer;
}
.history-link:hover {
  text-decoration: underline;
}
.num {
  text-align: right !important;
  font-variant-numeric: tabular-nums;
}
.status {
  display: inline-block;
  min-width: 2.5em;
  padding: 2px 7px;
  color: var(--color-text-muted);
  font-size: 11px;
  font-weight: 600;
  text-align: center;
  background: var(--color-bg);
  border-radius: var(--radius-pill, 999px);
}
.status.enabled {
  color: var(--color-primary);
  background: var(--color-primary-tint);
}
</style>
