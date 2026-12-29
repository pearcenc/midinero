<script setup lang="ts">
/**
 * AI Chat slide-out panel (feature #0044, panel model #0054).
 *
 * The global right-side chat panel rendered inside `App.vue`'s shell: a
 * message list with role-styled bubbles, an input + send button, a "New
 * session" button, a per-session **web search** toggle, a **data access**
 * toggle and a streaming indicator while a reply is in flight. Session
 * selection is driven entirely through the `chat` store
 * (`openChat` / `createNewSession` / `selectSession`), not a `/chat/:id?`
 * route.
 */
import {
  BookOpen,
  Bot,
  Paperclip,
  Plus,
  Send,
  ShieldCheck,
  Square,
  User,
} from '@lucide/vue'
import { useRouter } from 'vue-router'
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'

import { useServerRefresh } from '@/stores/dataSync'
import { useIdentityStore } from '@/stores/identity'
import ChatToolApprovals from '@/components/ChatToolApprovals.vue'
import ChatPlaybookDraft from '@/components/ChatPlaybookDraft.vue'
import {
  createPlaybookDraft,
  listPlaybookDrafts,
  listPlaybooks,
  verifyPlaybookUse,
} from '@/api/playbooks'
import type { Playbook, PlaybookDraft } from '@/api/playbooks'
import { useChatStore } from '@/stores/chat'
import { deleteUpload, uploadFiles } from '@/api/chat'
import type { ApprovalRequestEvent, McpChatApprovalScope } from '@/api/chat'
import type { ChatMessage, ChatUpload, SubTurn } from '@/api/types'
import ChatSubTurnBubble from '@/components/ChatSubTurnBubble.vue'
import ChatUploadChip from '@/components/ChatUploadChip.vue'
import { renderChatContent, sanitizeChatUrl } from '@/utils/chatHtml'

const store = useChatStore()
const router = useRouter()
const identity = useIdentityStore()
const showToolApprovals = ref(false)
const shield = ref<HTMLButtonElement>()
const transcript = ref<HTMLElement>()
let transcriptScroll = 0
function openToolApprovals(): void {
  transcriptScroll = transcript.value?.scrollTop ?? 0
  showPlaybooks.value = false
  store.playbookDraft = null
  showToolApprovals.value = true
}
async function closeToolApprovals(): Promise<void> {
  showToolApprovals.value = false
  await nextTick()
  if (transcript.value) transcript.value.scrollTop = transcriptScroll
  shield.value?.focus()
}

useServerRefresh(
  () => store.refreshMessages(),
  'any',
  () => !store.open || store.streaming,
)
const {
  messages,
  streaming,
  streamingElapsedSeconds,
  stopping,
  error,
  pendingApprovals,
  approving,
} = storeToRefs(store)
const input = ref('')
const composer = ref<HTMLTextAreaElement | null>(null)

/** A file attached in the composer, before the message is sent (#0414). */
interface Attachment {
  key: number
  name: string
  sizeBytes: number
  status: 'uploading' | 'ready' | 'refused'
  upload: ChatUpload | null
  error: string | null
}
const attachments = ref<Attachment[]>([])
const fileInput = ref<HTMLInputElement | null>(null)
const dragging = ref(false)
let attachmentKey = 0

const uploading = computed(() =>
  attachments.value.some((a) => a.status === 'uploading'),
)
const readyUploads = computed(() =>
  attachments.value.flatMap((a) =>
    a.status === 'ready' && a.upload ? [a.upload] : [],
  ),
)
const canSend = computed(
  () =>
    hasActiveSession.value &&
    !streaming.value &&
    !uploading.value &&
    (input.value.trim() !== '' || readyUploads.value.length > 0),
)

/** Upload each file on its own, so each chip has its own status. */
async function attach(files: Iterable<File>): Promise<void> {
  const sessionId = store.activeSessionId
  if (sessionId == null) return
  await Promise.all(
    Array.from(files).map(async (file) => {
      const attachment: Attachment = {
        key: ++attachmentKey,
        name: file.name,
        sizeBytes: file.size,
        status: 'uploading',
        upload: null,
        error: null,
      }
      attachments.value.push(attachment)
      const live = attachments.value[attachments.value.length - 1]!
      try {
        const [upload] = await uploadFiles(sessionId, [file])
        if (!attachments.value.some((a) => a.key === live.key)) {
          // Removed while it was uploading: drop the server's copy too.
          if (upload) void deleteUpload(sessionId, upload.id).catch(() => undefined)
          return
        }
        live.upload = upload ?? null
        live.name = upload?.name ?? file.name
        live.sizeBytes = upload?.size_bytes ?? file.size
        live.status = 'ready'
      } catch (err) {
        live.status = 'refused'
        live.error = err instanceof Error ? err.message : String(err)
      }
    }),
  )
}

async function removeAttachment(attachment: Attachment): Promise<void> {
  attachments.value = attachments.value.filter((a) => a.key !== attachment.key)
  const sessionId = store.activeSessionId
  if (attachment.upload && sessionId != null) {
    try {
      await deleteUpload(sessionId, attachment.upload.id)
    } catch {
      // Already gone or already sent; the chip is removed either way.
    }
  }
}

/** Hand a dropped statement to the reviewed import (#0417). */
function openImport(upload: ChatUpload): void {
  void router.push({
    name: 'import',
    query: { session: upload.session_id, upload: upload.id, name: upload.name },
  })
}

function pickFiles(): void {
  fileInput.value?.click()
}

function onPicked(event: Event): void {
  const target = event.target as HTMLInputElement
  if (target.files?.length) void attach(target.files)
  target.value = ''
}

function onDragOver(event: DragEvent): void {
  if (!hasActiveSession.value || !event.dataTransfer?.types.includes('Files')) return
  event.preventDefault()
  dragging.value = true
}

function onDrop(event: DragEvent): void {
  dragging.value = false
  if (!hasActiveSession.value || !event.dataTransfer?.files.length) return
  event.preventDefault()
  void attach(event.dataTransfer.files)
}

const selectedChanges = ref<Record<string, string[]>>({})
const viewingStream = computed(
  () => streaming.value && store.streamSessionId === store.activeSessionId,
)
const visibleApprovals = computed(() =>
  pendingApprovals.value.filter((item) => {
    const owner = item.mcp_session_id ?? store.streamSessionId
    return owner == null || owner === store.activeSessionId
  }),
)

watch(
  pendingApprovals,
  (approvals) => {
    for (const approval of approvals) {
      const ids = approval.changes.selectionIds
      if (
        ids &&
        approval.approval_kind !== 'attachment' &&
        selectedChanges.value[approval.grantId] == null
      )
        selectedChanges.value[approval.grantId] = [...ids]
    }
  },
  { deep: true },
)

const hasActiveSession = computed(() => store.activeSessionId != null)
const activeSession = computed(
  () => store.sessions.find((s) => s.id === store.activeSessionId) ?? null,
)
const showPlaybooks = ref(false)
const playbooks = ref<Playbook[]>([])
const drafts = ref<PlaybookDraft[]>([])
const visibleDrafts = computed(() =>
  drafts.value.filter((draft) => draft.session_id === store.activeSessionId),
)
const selectedPlaybook = ref<string>()
const draftTarget = ref<string>()
const playbookStatus = ref('')
const playbookBusy = ref(false)
const verifiedTurns = ref(new Set<number>())
const playbookButton = ref<HTMLButtonElement>()
let playbookRequest = 0

watch(
  () => store.activeSessionId,
  () => {
    attachments.value = []
    showToolApprovals.value = false
    showPlaybooks.value = false
    store.playbookDraft = null
    drafts.value = []
    selectedPlaybook.value = undefined
    draftTarget.value = undefined
    playbookStatus.value = ''
    playbookBusy.value = false
    playbookRequest++
  },
)

async function openPlaybooks(): Promise<void> {
  const id = store.activeSessionId
  if (id == null) return
  if (showPlaybooks.value) {
    showPlaybooks.value = false
    playbookButton.value?.focus()
    return
  }
  showToolApprovals.value = false
  store.playbookDraft = null
  showPlaybooks.value = true
  playbookBusy.value = true
  const request = ++playbookRequest
  const active = () => request === playbookRequest && id === store.activeSessionId
  try {
    const [library, pending] = await Promise.all([
      listPlaybooks(),
      listPlaybookDrafts(id),
    ])
    if (!active()) return
    playbooks.value = library.filter((entry) => !entry.archived)
    drafts.value = pending
  } catch (cause) {
    if (active()) playbookStatus.value = String(cause)
  } finally {
    if (active()) playbookBusy.value = false
  }
}

async function draftPlaybook(): Promise<void> {
  const id = store.activeSessionId
  if (id == null || streaming.value) return
  playbookBusy.value = true
  const request = ++playbookRequest
  const active = () => request === playbookRequest && id === store.activeSessionId
  try {
    const draft = await createPlaybookDraft(id, undefined, draftTarget.value)
    if (active()) openDraft(draft)
  } catch (cause) {
    if (active()) playbookStatus.value = String(cause)
  } finally {
    if (active()) playbookBusy.value = false
  }
}

function openDraft(draft: PlaybookDraft): void {
  if (draft.session_id === store.activeSessionId) store.playbookDraft = draft
}

async function verifyUse(turn: number): Promise<void> {
  const id = store.activeSessionId
  if (id == null || verifiedTurns.value.has(turn)) return
  try {
    await verifyPlaybookUse(id, turn)
    verifiedTurns.value.add(turn)
  } catch (cause) {
    if (id === store.activeSessionId) playbookStatus.value = String(cause)
  }
}

function closeDraft(title?: string): void {
  const id = store.playbookDraft?.id
  store.playbookDraft = null
  showPlaybooks.value = false
  drafts.value = drafts.value.filter((item) => item.id !== id)
  if (title) playbookStatus.value = `Saved playbook “${title}”.`
  playbookButton.value?.focus()
}

/** Why the provider cannot search, when it cannot; the toggle is then inert (#0329). */
const searchUnavailable = computed(() =>
  activeSession.value && activeSession.value.search_available === false
    ? (activeSession.value.search_unavailable_reason ?? 'Web search is unavailable.')
    : null,
)

function sourcesFor(message: ChatMessage): { url: string; title: string }[] {
  const seen = new Set<string>()
  return (message.web_citations ?? []).flatMap((citation) => {
    const url = sanitizeChatUrl(citation.url)
    if (!url || seen.has(url)) return []
    seen.add(url)
    return [{ url, title: citation.title || url }]
  })
}

async function newSession(): Promise<void> {
  await store.createNewSession()
}

async function send(): Promise<void> {
  if (!canSend.value || store.activeSessionId == null) return
  const text = input.value.trim()
  const uploads = readyUploads.value
  input.value = ''
  attachments.value = []
  composer.value?.focus()
  const playbook = selectedPlaybook.value
  selectedPlaybook.value = undefined
  showPlaybooks.value = false
  await store.send(text, uploads, playbook)
}

function onComposerEnter(event: KeyboardEvent): void {
  if (event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  if (!event.repeat) void send()
}

function stop(): void {
  void store.stop()
}

function onToggle(event: Event): void {
  void store.toggleSearch((event.target as HTMLInputElement).checked)
}

function onToggleData(event: Event): void {
  void store.toggleDataAccess((event.target as HTMLInputElement).checked)
}

async function onApprove(
  approval: ApprovalRequestEvent,
  scope?: McpChatApprovalScope,
): Promise<void> {
  try {
    if (scope) await store.approve(approval, undefined, scope)
    else await store.approve(approval, selectedChanges.value[approval.grantId])
  } catch (cause) {
    store.error = cause instanceof Error ? cause.message : String(cause)
  }
}

function onDeny(approval: ApprovalRequestEvent): void {
  void store.deny(approval).catch((cause) => {
    store.error = cause instanceof Error ? cause.message : String(cause)
  })
}

/**
 * Column headers for an approval card's change table. The backend always sends
 * `changes`; this defends against a missing/empty payload by falling back to a
 * single "Change" column holding the plain description, so every card renders a
 * table.
 */
function changeColumns(approval: ApprovalRequestEvent): string[] {
  const cols = approval.changes?.columns
  return cols?.length ? cols : ['Change']
}

function changeRows(approval: ApprovalRequestEvent): string[][] {
  const rows = approval.changes?.rows
  if (rows?.length) return rows
  return [[approval.description]]
}

function isSelectable(approval: ApprovalRequestEvent): boolean {
  return !!approval.changes.selectionIds?.length
}

function isSelected(approval: ApprovalRequestEvent, selectionId: string): boolean {
  return selectedChanges.value[approval.grantId]?.includes(selectionId) ?? false
}

function toggleSelection(approval: ApprovalRequestEvent, selectionId: string): void {
  const current = selectedChanges.value[approval.grantId] ?? []
  if (approval.approval_kind === 'attachment') {
    selectedChanges.value[approval.grantId] = [selectionId]
    return
  }
  selectedChanges.value[approval.grantId] = current.includes(selectionId)
    ? current.filter((id) => id !== selectionId)
    : [...current, selectionId]
}

function selectionEmpty(approval: ApprovalRequestEvent): boolean {
  return (
    isSelectable(approval) && !(selectedChanges.value[approval.grantId]?.length ?? 0)
  )
}

/**
 * Rich change tables already contain the full review detail. Show the prose
 * description only for a missing or one-column fallback table, where it is the
 * only reliable place a label/action may be visible.
 */
function needsApprovalDescription(approval: ApprovalRequestEvent): boolean {
  return !approval.changes?.rows?.length || approval.changes.columns.length <= 1
}

/** Flip a sub-turn bubble between collapsed and expanded (#0053). */
function toggleSubTurn(subturn: SubTurn): void {
  subturn.expanded = !subturn.expanded
}

onMounted(() => {
  void store.loadSessions()
})
</script>

<template>
  <div
    class="chat-panel"
    :class="{ 'chat-panel--dragging': dragging }"
    data-test="chat-panel"
    @dragover="onDragOver"
    @dragleave="dragging = false"
    @drop="onDrop"
  >
    <header class="mn-title-bar" data-test="chat-titlebar">
      <h1 class="mn-page-title">
        <Bot :size="18" aria-hidden="true" />
        AI Chat
      </h1>
      <div class="chat-controls">
        <button
          v-if="hasActiveSession"
          class="mn-btn mn-btn--sm"
          data-test="open-session-report"
          @click="
            router.push({
              name: 'session-report',
              params: { sessionId: store.activeSessionId! },
            })
          "
        >
          Report
        </button>
        <button
          class="mn-btn mn-btn--accent"
          data-test="new-session"
          aria-label="New session"
          title="New session"
          @click="newSession"
        >
          <Plus :size="16" aria-hidden="true" />
        </button>
      </div>
    </header>

    <!-- The current chat title is a fixed sub-section below the title bar, so
         it never scrolls with the message list (feature #0054). -->
    <div class="chat-subtitle" data-test="chat-subtitle">
      <h2 class="chat-title" data-test="chat-title">
        {{ activeSession?.title ?? 'AI Chat' }}
      </h2>
    </div>

    <p
      v-if="searchUnavailable"
      class="search-unavailable"
      data-test="search-unavailable"
    >
      Web search is off for this provider: {{ searchUnavailable }}.
    </p>

    <p v-if="error" class="mn-error" data-test="chat-error">{{ error }}</p>

    <div
      v-if="visibleApprovals.length"
      v-show="!showToolApprovals && !showPlaybooks && !store.playbookDraft"
      class="approval-list"
      data-test="approval-list"
    >
      <div
        v-for="approval in visibleApprovals"
        :key="approval.grantId"
        class="approval-card"
        data-test="approval-card"
      >
        <p class="approval-title">
          {{
            approval.approval_kind === 'attachment'
              ? 'Attach a file from this service'
              : 'Approval needed'
          }}
        </p>
        <p
          v-if="needsApprovalDescription(approval)"
          class="approval-description"
          data-test="approval-description"
        >
          {{ approval.description }}
        </p>
        <div class="approval-table-scroll">
          <table class="approval-table" data-test="approval-table">
            <thead>
              <tr>
                <th v-if="isSelectable(approval)" scope="col">Select</th>
                <th v-for="col in changeColumns(approval)" :key="col">{{ col }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, i) in changeRows(approval)" :key="i">
                <td v-if="isSelectable(approval)">
                  <input
                    :type="
                      approval.approval_kind === 'attachment' ? 'radio' : 'checkbox'
                    "
                    :name="`selection-${approval.grantId}`"
                    :checked="isSelected(approval, approval.changes.selectionIds![i])"
                    :aria-label="`Select ${approval.approval_kind === 'attachment' ? row[1] : 'change for ' + (row[1] ?? row[0])}`"
                    data-test="approval-selection"
                    @change="
                      toggleSelection(approval, approval.changes.selectionIds![i])
                    "
                  />
                </td>
                <td v-for="(cell, j) in row" :key="j" :data-test="`approval-cell-${j}`">
                  {{ cell }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p
          v-if="approval.requires_care && !approval.mcp_service"
          class="approval-care"
          data-test="approval-care"
        >
          This action is destructive and cannot be undone.
        </p>
        <div class="approval-actions">
          <!-- No role gate here: a ReadOnly session's agent is built without
               every write tool (#0186, #0191), so no approval card can reach a
               read-only viewer in the first place. -->
          <button
            class="mn-btn mn-btn--primary"
            :disabled="approving || selectionEmpty(approval)"
            data-test="approval-approve"
            @click="onApprove(approval)"
          >
            {{
              approval.approval_kind === 'attachment'
                ? 'Attach and review'
                : approval.mcp_service
                  ? 'Approve once'
                  : 'Approve'
            }}
          </button>
          <button
            v-if="approval.mcp_service && identity.canWrite"
            type="button"
            class="mn-btn"
            @click="openToolApprovals"
          >
            Tool approvals
          </button>
          <button
            v-if="
              approval.mcp_tool && approval.mcp_session_id === store.activeSessionId
            "
            class="mn-btn"
            :disabled="approving"
            data-test="approval-approve-tool"
            @click="onApprove(approval, 'tool')"
          >
            Allow this tool for this chat
          </button>
          <button
            v-if="
              approval.mcp_service && approval.mcp_session_id === store.activeSessionId
            "
            class="mn-btn"
            :disabled="approving"
            data-test="approval-approve-chat"
            @click="onApprove(approval, 'service')"
          >
            Allow all selected tools for this chat
          </button>
          <button
            class="mn-btn"
            :disabled="approving"
            data-test="approval-deny"
            @click="onDeny(approval)"
          >
            Deny
          </button>
        </div>
      </div>
    </div>

    <div v-if="!hasActiveSession" class="chat-empty" data-test="chat-empty">
      <Bot :size="28" aria-hidden="true" />
      <p>Start a new conversation with the AI assistant.</p>
      <button
        class="mn-btn mn-btn--accent"
        data-test="empty-new-session"
        @click="newSession"
      >
        <Plus :size="16" aria-hidden="true" />
        <span>New session</span>
      </button>
    </div>

    <div
      v-else
      v-show="!showToolApprovals && !showPlaybooks && !store.playbookDraft"
      ref="transcript"
      class="chat-messages"
      data-test="chat-messages"
    >
      <div
        v-for="message in messages"
        :key="message.id === -1 ? `pending-${message.created_at}` : message.id"
        class="chat-message"
        :class="`chat-message--${message.role}`"
        :data-test="`chat-message-${message.role}`"
      >
        <span class="chat-message-role">
          <User v-if="message.role === 'user'" :size="13" aria-hidden="true" />
          <Bot v-else :size="13" aria-hidden="true" />
          {{ message.role === 'user' ? 'You' : 'Assistant' }}
        </span>
        <template
          v-for="entry in message.activity?.filter(
            (item) => item.type === 'playbook_recalled',
          )"
          :key="entry.playbook_id"
        >
          <p data-test="recalled-playbook">
            Playbook {{ entry.title }} · revision {{ entry.revision }} · {{ entry.match
            }}<br />{{ entry.scope }}
          </p>
          <button
            v-if="
              identity.canWrite &&
              message.turn_id &&
              message.id !== -1 &&
              activeSession?.tools_enabled
            "
            class="mn-btn mn-btn--sm"
            type="button"
            :disabled="verifiedTurns.has(message.turn_id)"
            @click="verifyUse(message.turn_id)"
          >
            {{
              verifiedTurns.has(message.turn_id)
                ? 'Outcome verified'
                : 'Verify playbook outcome'
            }}
          </button>
        </template>
        <div
          v-if="message.uploads?.length"
          class="chat-uploads"
          data-test="chat-message-uploads"
        >
          <ChatUploadChip
            v-for="upload in message.uploads"
            :key="upload.id"
            :name="upload.name"
            :size-bytes="upload.size_bytes"
            :media-type="upload.media_type"
            :importable="upload.importable"
            :import-warning="upload.import_warning"
            :notice="upload.sandbox_notice"
            status="sent"
            @import="openImport(upload)"
          />
        </div>
        <div class="chat-message-content">
          <template v-if="message.content">
            <template
              v-for="(seg, i) in renderChatContent(
                message.content,
                streaming && message.id === -1,
                message.role,
              )"
              :key="i"
            >
              <p
                v-if="seg.kind === 'text'"
                class="chat-text"
                data-test="chat-text-segment"
              >
                {{ seg.text }}
              </p>
              <!-- eslint-disable vue/no-v-html -- seg.html is already sanitized
                   by DOMPurify in utils/chatHtml before it reaches v-html, so
                   rendering it is safe by construction. -->
              <div
                v-else
                class="chat-html"
                data-test="chat-html-segment"
                v-html="seg.html"
              ></div>
              <!-- eslint-enable vue/no-v-html -->
            </template>
          </template>
          <p
            v-else-if="streaming && message.role === 'assistant'"
            class="chat-stream"
            data-test="chat-stream-placeholder"
          >
            …
          </p>
        </div>
        <div
          v-if="sourcesFor(message).length"
          class="chat-sources"
          data-test="chat-sources"
        >
          <span>Sources</span>
          <ul>
            <li v-for="source in sourcesFor(message)" :key="source.url">
              <a :href="source.url" target="_blank" rel="noopener noreferrer">{{
                source.title
              }}</a>
            </li>
          </ul>
        </div>
        <div
          v-if="message.role === 'assistant' && message.subTurns?.length"
          class="chat-subturns"
          data-test="chat-subturns"
        >
          <ChatSubTurnBubble
            v-for="(subturn, i) in message.subTurns"
            :key="subturn.id"
            :subturn="subturn"
            :index="i + 1"
            @toggle="toggleSubTurn(subturn)"
          />
        </div>
      </div>
    </div>

    <ChatToolApprovals
      v-if="showToolApprovals && activeSession"
      :session-id="activeSession.id"
      :tools-enabled="activeSession.tools_enabled"
      @close="closeToolApprovals"
    />

    <ChatPlaybookDraft
      v-if="store.playbookDraft"
      :key="store.playbookDraft.id"
      :draft="store.playbookDraft"
      @close="closeDraft()"
      @saved="closeDraft"
    />
    <section
      v-else-if="showPlaybooks"
      class="playbook-chooser"
      aria-label="Chat playbooks"
    >
      <h3>Playbooks</h3>
      <label>
        Apply to the next message
        <select v-model="selectedPlaybook" :disabled="playbookBusy">
          <option :value="undefined">Find a matching playbook automatically</option>
          <option v-for="item in playbooks" :key="item.id" :value="item.id">
            {{ item.body.title }} · {{ item.body.scope }}
          </option>
        </select>
      </label>
      <label v-if="playbooks.length">
        Draft a revision for
        <select v-model="draftTarget" :disabled="playbookBusy">
          <option :value="undefined">
            New playbook or the procedure used in the latest task
          </option>
          <option v-for="item in playbooks" :key="item.id" :value="item.id">
            {{ item.body.title }}
          </option>
        </select>
      </label>
      <p>
        <button
          class="mn-btn"
          type="button"
          :disabled="streaming || playbookBusy"
          @click="draftPlaybook"
        >
          Draft from latest task
        </button>
      </p>
      <ul v-if="visibleDrafts.length">
        <li v-for="draft in visibleDrafts" :key="draft.id">
          <button class="mn-btn" type="button" @click="openDraft(draft)">
            {{ draft.body.title }}
          </button>
        </li>
      </ul>
    </section>

    <footer class="chat-input-bar">
      <p v-if="playbookStatus" role="status">{{ playbookStatus }}</p>
      <p v-if="viewingStream" class="streaming" data-test="streaming">
        <span class="spinner" aria-hidden="true" />
        Assistant is working… {{ streamingElapsedSeconds }}s
      </p>
      <p v-else-if="streaming" role="status">Another chat has an active turn.</p>
      <div v-if="attachments.length" class="chat-uploads" data-test="chat-attachments">
        <ChatUploadChip
          v-for="attachment in attachments"
          :key="attachment.key"
          :name="attachment.name"
          :size-bytes="attachment.sizeBytes"
          :status="attachment.status"
          :media-type="attachment.upload?.media_type"
          :error="attachment.error"
          :notice="attachment.upload?.sandbox_notice"
          :importable="attachment.upload?.importable"
          :import-warning="attachment.upload?.import_warning"
          removable
          @remove="removeAttachment(attachment)"
          @import="attachment.upload && openImport(attachment.upload)"
        />
        <p
          v-if="activeSession && !activeSession.tools_enabled"
          class="chat-uploads-hint"
          data-test="attachments-need-data-access"
        >
          Turn on Data access so the assistant can open attached files.
        </p>
      </div>
      <textarea
        ref="composer"
        v-model="input"
        class="chat-composer"
        rows="1"
        data-test="chat-input"
        aria-label="Message"
        aria-describedby="chat-composer-help"
        placeholder="Ask the assistant…"
        :disabled="!hasActiveSession"
        @keydown.enter.exact="onComposerEnter"
      ></textarea>
      <p id="chat-composer-help" class="chat-composer-help">
        Enter to send · Shift+Enter for a new line
      </p>
      <div class="chat-input-row">
        <button
          type="button"
          class="mn-btn"
          data-test="chat-attach"
          aria-label="Attach files"
          title="Attach files"
          :disabled="!hasActiveSession || streaming"
          @click="pickFiles"
        >
          <Paperclip :size="16" aria-hidden="true" />
        </button>
        <button
          v-if="identity.canWrite"
          ref="shield"
          type="button"
          class="mn-btn"
          aria-label="Tool approvals"
          title="Tool approvals"
          :aria-expanded="showToolApprovals"
          :disabled="!hasActiveSession"
          @click="showToolApprovals ? closeToolApprovals() : openToolApprovals()"
        >
          <ShieldCheck :size="16" aria-hidden="true" />
        </button>
        <button
          v-if="identity.canWrite && activeSession?.tools_enabled"
          ref="playbookButton"
          type="button"
          class="mn-btn"
          title="Playbooks"
          aria-label="Playbooks"
          :aria-expanded="showPlaybooks"
          @click="openPlaybooks"
        >
          <BookOpen :size="16" aria-hidden="true" />
        </button>
        <input
          ref="fileInput"
          type="file"
          multiple
          hidden
          data-test="chat-file-input"
          @change="onPicked"
        />
        <button
          v-if="!viewingStream"
          type="button"
          class="mn-btn mn-btn--primary"
          data-test="chat-send"
          aria-label="Send message"
          title="Send message"
          :disabled="!canSend"
          @click="send"
        >
          <Send :size="16" aria-hidden="true" />
        </button>
        <button
          v-else
          type="button"
          class="mn-btn"
          data-test="chat-stop"
          :disabled="stopping"
          @click="stop"
        >
          <Square :size="16" aria-hidden="true" />
          <span>{{ stopping ? 'Stopping…' : 'Stop' }}</span>
        </button>
      </div>
      <div class="chat-input-options">
        <label
          class="search-toggle"
          data-test="search-toggle-label"
          :title="searchUnavailable ?? undefined"
        >
          <input
            type="checkbox"
            data-test="search-toggle"
            :checked="activeSession?.search_enabled ?? false"
            :disabled="!hasActiveSession || searchUnavailable !== null"
            @change="onToggle"
          />
          <span>Web search</span>
        </label>
        <label class="search-toggle" data-test="data-toggle-label">
          <input
            type="checkbox"
            data-test="data-toggle"
            :checked="activeSession?.tools_enabled ?? false"
            :disabled="!hasActiveSession"
            @change="onToggleData"
          />
          <span>Data access</span>
        </label>
      </div>
    </footer>
  </div>
</template>

<style scoped>
.chat-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  box-sizing: border-box;
}
/* The current chat title lives in a fixed sub-section below the title bar and
   above the scrolling messages, so it never scrolls away. `flex` +
   `align-items: center` with symmetric vertical padding keeps the title
   vertically centered in the strip. */
.chat-subtitle {
  display: flex;
  align-items: center;
  padding: 8px 16px;
  border-bottom: 1px solid var(--color-border);
  flex-shrink: 0;
}
/* The chat title is a subtitle, not a heading: regular (non-bold) italic text. */
.chat-title {
  margin: 0;
  font-size: 15px;
  font-weight: 400;
  font-style: italic;
  color: var(--color-text);
  line-height: 1.4;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.chat-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 12px;
}
.chat-input-options {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  margin-top: 8px;
}
.search-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: var(--color-text-muted);
  cursor: pointer;
}
.search-unavailable {
  margin: 0;
  padding: 4px 16px;
  font-size: 12px;
  color: var(--color-text-muted);
}
.chat-empty {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  color: var(--color-text-muted);
}
.playbook-chooser {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 16px 20px;
}
.playbook-chooser select {
  width: 100%;
}
.chat-messages {
  flex: 1;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 20px;
}
/* Bubbles span the panel width — the panel is the app's narrowest column and
   holds its longest content, so the left/right split is dropped and the role
   is carried by the label, the background tint, and the left rule (#0244). */
.chat-message {
  padding: 10px 12px;
  border-radius: var(--radius-md);
  border: 1px solid var(--color-border);
  border-left-width: 3px;
}
.chat-message--user {
  background: var(--color-primary-tint);
  border-left-color: var(--color-primary);
}
.chat-message--assistant {
  background: var(--color-surface);
  border-left-color: var(--color-border);
}
.chat-message-role {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  text-transform: uppercase;
  color: var(--color-text-muted);
}
.chat-message--user .chat-message-role {
  color: var(--color-primary-strong);
}
.chat-message-content {
  margin: 6px 0 0;
  word-break: break-word;
}
/* Plain prose segments keep pre-wrap (paragraph breaks, spacing) — the
   message's normal wrapping look. */
.chat-text {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
}
.chat-text + .chat-text,
.chat-text + .chat-html,
.chat-html + .chat-text,
.chat-html + .chat-html {
  margin-top: 8px;
}
/* Sanitized Markdown and fenced HTML render inside the message bubble.
   Tables are compact so they fit the ~500px-wide chat panel. */
.chat-html {
  margin: 0;
  overflow-x: auto;
}
.chat-html :deep(p) {
  margin: 0;
}
.chat-html :deep(p + p),
.chat-html :deep(table + p) {
  margin-top: 8px;
}
.chat-html :deep(pre) {
  overflow-x: auto;
  white-space: pre;
}
.chat-html :deep(table) {
  border-collapse: collapse;
  width: 100%;
  font-size: 13px;
}
.chat-html :deep(th),
.chat-html :deep(td) {
  padding: 4px 8px;
  text-align: left;
  border-bottom: 1px solid var(--color-border);
}
.chat-stream {
  margin: 0;
}
.chat-sources {
  margin-top: 0.5rem;
  color: var(--color-text-muted);
  font-size: 0.85rem;
}
.chat-sources ul {
  margin: 0.25rem 0 0;
  padding-left: 1.25rem;
}
.chat-sources a {
  color: var(--color-primary-strong);
}
/* Collapsed sub-turn bubbles nested under the assistant reply (#0053). The
   bubbles flex-wrap so a wider wrapper still hugs its content. */
.chat-subturns {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  max-width: 100%;
  margin-top: 2px;
}
.chat-input-bar {
  flex-shrink: 0;
  padding: 12px 20px 20px;
}
.chat-panel--dragging {
  outline: 2px dashed var(--color-accent);
  outline-offset: -6px;
}
.chat-uploads {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 6px 0 8px;
}
.chat-uploads-hint {
  flex-basis: 100%;
  margin: 0;
  font-size: 12px;
  color: var(--color-text-muted);
}
.streaming {
  margin: 0 0 8px;
  font-size: 12px;
  color: var(--color-text-muted);
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.spinner {
  width: 11px;
  height: 11px;
  border-radius: 50%;
  border: 2px solid var(--color-border);
  border-top-color: var(--color-accent);
  animation: spin 0.8s linear infinite;
}
@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
.chat-input-row {
  display: flex;
  gap: 8px;
}
.chat-input-row button:last-child {
  margin-inline-start: auto;
}
.chat-composer {
  display: block;
  width: 100%;
  field-sizing: content;
  min-height: calc(1lh + 22px);
  max-height: min(calc(8lh + 22px), 30vh);
  overflow-y: auto;
  resize: none;
  padding: 10px 12px;
  border-radius: var(--radius-md);
  border: 1px solid var(--color-border);
  background: var(--color-surface);
  color: var(--color-text);
  font: inherit;
  line-height: 1.4;
}
.chat-composer-help {
  margin: 4px 0 8px;
  color: var(--color-text-muted);
  font-size: 12px;
}
.approval-list {
  /* Pending write-approval confirmations can be very tall — the concrete
     before->after descriptions enumerate every affected row (e.g. a bulk label
     assignment to dozens of entries). The list sits above the scrolling
     message list, so it must scroll on its own: a tall confirmation and its
     Approve/Deny buttons stay reachable instead of growing the flex column
     past the panel's height and getting clipped by its overflow:hidden. */
  flex: 0 1 auto;
  min-height: 0;
  max-height: 45%;
  overflow-y: auto;
}
.approval-card {
  margin: 8px 20px;
  padding: 12px 14px;
  border: 1px solid var(--color-accent);
  border-radius: var(--radius-md);
  background: var(--color-surface);
}
.approval-title {
  margin: 0 0 8px;
  font-weight: 600;
  font-size: 14px;
}
.approval-description {
  margin: 0 0 8px;
  font-size: 13px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
/* The change table is the card's primary content (#change-table). Headers use
   a subtle standalone style (no full-width background) so the table reads
   compactly inside the narrow 500px-ish chat panel. */
.approval-table-scroll {
  max-width: 100%;
  overflow-x: auto;
}
.approval-table {
  width: 100%;
  min-width: max-content;
  border-collapse: collapse;
  margin-bottom: 8px;
  font-size: 13px;
}
.approval-table th,
.approval-table td {
  padding: 4px 8px;
  text-align: left;
  vertical-align: top;
  border-bottom: 1px solid var(--color-border);
  word-break: break-word;
}
.approval-table thead th {
  font-weight: 600;
  color: var(--color-text-muted);
  white-space: nowrap;
}
.approval-table tbody tr:last-child td {
  border-bottom: none;
}
.approval-care {
  margin: 0 0 8px;
  font-size: 13px;
  color: var(--color-danger, #b3261e);
}
.approval-actions,
.approval-session {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.approval-session {
  align-items: center;
  justify-content: space-between;
}
</style>
