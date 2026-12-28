import { ref } from 'vue'
import { defineStore } from 'pinia'
import type { PlaybookDraft } from '@/api/playbooks'

import {
  approveGrant,
  cancelTurn,
  closeMessageStream,
  createSession,
  deleteSession,
  denyGrant,
  listMessages,
  listSessions,
  sendMessage,
  updateSession,
} from '@/api/chat'
import type {
  ApprovalRequestEvent,
  McpChatApprovalScope,
  OpenImportEvent,
  ReportUpdatedEvent,
} from '@/api/chat'
import type {
  ActivityEntry,
  ChatMessage,
  ChatSession,
  ChatUpload,
  SubTurn,
} from '@/api/types'

/**
 * Single source of truth for the AI Chat slide-out panel + sidebar
 * (feature #0044, panel model #0054).
 *
 * Holds the session list (sidebar), the active session's messages, and the
 * panel's open/close state (the chat is a global right-side panel, not a
 * `/chat/:id?` page). `send()` appends the user message locally, opens an empty
 * assistant bubble, and streams the reply into it as `token` events arrive —
 * then refreshes the session list so the derived title / search toggle / recent
 * ordering reflect the server. Committed state is refreshed by the live feed.
 */
export const useChatStore = defineStore('chat', () => {
  const reportRequested = ref<{ event: ReportUpdatedEvent; sequence: number } | null>(
    null,
  )
  let reportSequence = 0
  /** The agent asked to open the Import page on an uploaded statement (#0417). */
  const importRequested = ref<OpenImportEvent | null>(null)
  const sessions = ref<ChatSession[]>([])
  const activeSessionId = ref<number | null>(null)
  const playbookDraft = ref<PlaybookDraft | null>(null)
  const messages = ref<ChatMessage[]>([])
  /** Whether the global chat slide-out panel is open (feature #0054). */
  const open = ref(false)
  const loading = ref(false)
  const streaming = ref(false)
  const streamSessionId = ref<number | null>(null)
  let streamMessages: ChatMessage[] | null = null
  const activeTurnId = ref<number | null>(null)
  const streamingElapsedSeconds = ref(0)
  const stopping = ref(false)
  const error = ref<string | null>(null)
  /** Approval cards awaiting the user's Approve/Deny (data access). A single
   * turn can surface several gated writes, so this is a queue: each card is
   * actionable and is removed independently when its grant resolves. */
  const pendingApprovals = ref<ApprovalRequestEvent[]>([])
  /** True while an Approve/Deny grant request is in flight (guards double-submit). */
  const approving = ref(false)

  let sessionRead = 0
  async function loadSessions(passive = false): Promise<void | false> {
    const request = ++sessionRead
    if (!passive) loading.value = true
    try {
      const loaded = await listSessions()
      if (request !== sessionRead) return
      sessions.value = loaded
      if (!passive) error.value = null
    } catch (err) {
      if (request === sessionRead && !passive)
        error.value = err instanceof Error ? err.message : String(err)
      return false
    } finally {
      if (request === sessionRead) loading.value = false
    }
  }

  /**
   * Create a session and open the panel on it. When the server refuses (no
   * chat model configured is a 503 with instructions), the panel still opens
   * and shows that message rather than the click doing nothing.
   */
  async function createNewSession(): Promise<ChatSession | null> {
    let created: ChatSession
    try {
      created = await createSession()
    } catch (err) {
      error.value = err instanceof Error ? err.message : String(err)
      open.value = true
      return null
    }
    error.value = null
    await loadSessions()
    activeSessionId.value = created.id
    messages.value = []
    open.value = true
    return created
  }

  async function removeSession(id: number): Promise<void> {
    await deleteSession(id)
    if (activeSessionId.value === id) {
      activeSessionId.value = null
      messages.value = []
    }
    await loadSessions()
  }

  /**
   * Most recent session by `updated_at` (fallback: the first in list order).
   * Used by `openChat()` to default to the latest conversation.
   */
  function mostRecentSessionId(): number | null {
    if (sessions.value.length === 0) return null
    return [...sessions.value].sort((a, b) =>
      b.updated_at.localeCompare(a.updated_at),
    )[0].id
  }

  function toggleChat(): void {
    open.value = !open.value
  }

  /** Open the panel at the given session, or the most recent one by default. */
  function openChat(sessionId?: number): void {
    open.value = true
    if (sessionId !== undefined) {
      void selectSession(sessionId)
    } else {
      const id = mostRecentSessionId()
      if (id != null) void selectSession(id)
    }
  }

  function closeChat(): void {
    open.value = false
  }

  let messageRead = 0

  async function selectSession(id: number): Promise<void> {
    const changed = activeSessionId.value !== id
    activeSessionId.value = id
    error.value = null
    if (id === streamSessionId.value && streamMessages) {
      messages.value = streamMessages
      return
    }
    if (changed) messages.value = []
    await refreshMessages(false)
  }

  async function refreshMessages(passive = true): Promise<void | false> {
    const id = activeSessionId.value
    if (id == null || id === streamSessionId.value) return
    const request = ++messageRead
    const stale = () =>
      request !== messageRead ||
      activeSessionId.value !== id ||
      id === streamSessionId.value
    try {
      const loaded = (await listMessages(id)).map(hydrateWorkTrail)
      if (stale()) return false
      const expanded = new Set(
        messages.value.flatMap(
          (message) =>
            message.subTurns?.filter((item) => item.expanded).map((item) => item.id) ??
            [],
        ),
      )
      for (const message of loaded)
        for (const item of message.subTurns ?? []) item.expanded = expanded.has(item.id)
      messages.value = loaded
    } catch (err) {
      if (stale()) return
      if (!passive) {
        messages.value = []
        error.value = err instanceof Error ? err.message : String(err)
      } else if (err instanceof Error && err.message === 'chat session not found') {
        // Keep the composer draft; this session can no longer accept it.
        messages.value = []
        error.value = 'This chat session is no longer available.'
      } else {
        return false
      }
    }
  }

  function toolOutcome(entry: ActivityEntry): string {
    if (entry.policy) {
      const rule = entry.policy.tool ? 'tool rule' : 'service rule'
      const scope = entry.policy.scope === 'session' ? 'this chat' : 'standing'
      return `${entry.ok ? 'Completed' : (entry.error ?? 'Failed')} · ${scope} ${rule}`
    }
    if (entry.ok) {
      if (entry.kind === 'report' && entry.render_status) {
        if (entry.render_status === 'not_rendered' || entry.render_status === 'pending')
          return 'Saved; render not verified'
        return entry.render_status === 'ok'
          ? 'Rendered'
          : `Render: ${entry.render_status}`
      }
      if (
        entry.tool === 'query_financial_data' &&
        typeof entry.query_result_rows === 'number'
      ) {
        const rows = entry.query_result_rows
        return `Completed (${rows} ${rows === 1 ? 'row' : 'rows'})`
      }
      return entry.kind === 'write' ? 'Completed (approved)' : 'Completed'
    }
    if (entry.approved === false) {
      return entry.decision === 'timeout'
        ? 'Not approved (timed out)'
        : 'Not approved (denied)'
    }
    return entry.error ? `Failed: ${entry.error}` : 'Failed'
  }

  function hydrateWorkTrail(message: ChatMessage): ChatMessage {
    if (message.role !== 'assistant' || !message.activity?.length) return message
    const subTurns: SubTurn[] = message.activity
      .filter((entry) => entry.type !== 'playbook_recalled')
      .map((entry, index) =>
        entry.type === 'provider_failure'
          ? {
              id: `activity-${message.id}-${index}`,
              title: 'Provider interrupted',
              summary: 'Completed results saved; task may be incomplete.',
              text: null,
              expanded: false,
            }
          : entry.type === 'subturn'
            ? {
                id: `activity-${message.id}-${index}`,
                title: entry.title || 'Working',
                summary: entry.summary || null,
                text: entry.text || null,
                expanded: false,
              }
            : {
                id: `activity-${message.id}-${index}`,
                title:
                  entry.kind === 'report'
                    ? `Report: ${entry.tool || 'tool'}`
                    : entry.kind === 'write'
                      ? `Write: ${entry.tool || 'tool'}`
                      : `Read: ${entry.tool || 'tool'}`,
                summary: toolOutcome(entry),
                text: null,
                tool: entry.tool,
                kind: entry.kind,
                args: entry.args,
                expanded: false,
              },
      )
    return { ...message, subTurns }
  }

  async function toggleSearch(enabled: boolean): Promise<void> {
    if (activeSessionId.value == null) return
    const id = activeSessionId.value
    await updateSession(id, { search_enabled: enabled })
    sessionRead++
    loading.value = false
    const session = sessions.value.find((s) => s.id === id)
    if (session) session.search_enabled = enabled
  }

  /** Toggle the session's data-tools (read/write) access (default off). */
  async function toggleDataAccess(enabled: boolean): Promise<void> {
    if (activeSessionId.value == null) return
    const id = activeSessionId.value
    await updateSession(id, { tools_enabled: enabled })
    sessionRead++
    loading.value = false
    const session = sessions.value.find((s) => s.id === id)
    if (session) session.tools_enabled = enabled
  }

  /** Approve a pending write; the suspended write tool then executes. */
  async function approve(
    approval: ApprovalRequestEvent,
    selectionIds?: string[],
    scope?: McpChatApprovalScope,
  ): Promise<void> {
    if (approving.value) return
    approving.value = true
    try {
      if (
        approval.approval_kind === 'attachment' &&
        approval.mcp_session_id != null &&
        approval.turn_id != null
      ) {
        await approveGrant(approval.grantId, selectionIds, undefined, {
          chat_session_id: approval.mcp_session_id,
          chat_turn_id: approval.turn_id,
        })
      } else if (scope) await approveGrant(approval.grantId, undefined, scope)
      else if (selectionIds) await approveGrant(approval.grantId, selectionIds)
      else await approveGrant(approval.grantId)
      pendingApprovals.value = pendingApprovals.value.filter(
        (a) => a.grantId !== approval.grantId,
      )
    } finally {
      approving.value = false
    }
  }

  /** Deny a pending write; the write tool reports "not approved". */
  async function deny(approval: ApprovalRequestEvent): Promise<void> {
    if (approving.value) return
    approving.value = true
    try {
      await denyGrant(approval.grantId)
      pendingApprovals.value = pendingApprovals.value.filter(
        (a) => a.grantId !== approval.grantId,
      )
    } finally {
      approving.value = false
    }
  }

  async function send(
    content: string,
    uploads: ChatUpload[] = [],
    playbookId?: string,
  ): Promise<void> {
    const sessionId = activeSessionId.value
    if (sessionId == null || streaming.value) return
    error.value = null

    messages.value.push({
      id: -1,
      role: 'user',
      content,
      uploads,
      created_at: new Date().toISOString(),
    })
    const assistantIndex =
      messages.value.push({
        id: -1,
        role: 'assistant',
        content: '',
        created_at: new Date().toISOString(),
      }) - 1

    const turnMessages = messages.value
    const assistant = turnMessages[assistantIndex]!
    streamMessages = turnMessages
    streamSessionId.value = sessionId
    messageRead++
    streaming.value = true
    activeTurnId.value = null
    streamingElapsedSeconds.value = 0
    stopping.value = false
    let sendError: string | null = null
    let capturedUpload = false
    try {
      await sendMessage(
        sessionId,
        content,
        (event) => {
          if (event.type === 'turn_started') {
            activeTurnId.value = event.turn_id
            assistant.turn_id = event.turn_id
          } else if (event.type === 'heartbeat') {
            activeTurnId.value = event.turn_id
            streamingElapsedSeconds.value = event.elapsed_seconds
          } else if (event.type === 'token') {
            if (event.subturn) {
              const subTurn = assistant.subTurns?.find((s) => s.id === event.subturn)
              if (subTurn) subTurn.text = (subTurn.text ?? '') + event.text
            } else {
              assistant.content += event.text
            }
          } else if (event.type === 'done') {
            assistant.content = event.content
            assistant.id = event.message_id
            assistant.web_citations = event.web_citations ?? []
            if (event.recovery) {
              const subTurns = (assistant.subTurns ??= [])
              subTurns.push({
                id: `provider-failure-${event.message_id}`,
                title: 'Provider interrupted',
                summary: 'Completed results saved; task may be incomplete.',
                text: null,
                expanded: false,
              })
            }
            pendingApprovals.value = []
          } else if (event.type === 'error') {
            turnMessages.splice(assistantIndex, 1)
            pendingApprovals.value = []
            sendError = event.detail
          } else if (event.type === 'playbook_recalled') {
            assistant.activity = [...(assistant.activity ?? []), event]
          } else if (event.type === 'playbook_draft') {
            if (activeSessionId.value === sessionId) playbookDraft.value = event.draft
          } else if (event.type === 'open_import') {
            if (activeSessionId.value === sessionId && event.session_id === sessionId)
              importRequested.value = event
          } else if (event.type === 'report_updated') {
            if (activeSessionId.value === sessionId && event.session_id === sessionId)
              reportRequested.value = { event, sequence: ++reportSequence }
          } else if (event.type === 'tool') {
            const subTurns = (assistant.subTurns ??= [])
            subTurns.push({
              id: `tool-${subTurns.length + 1}`,
              title:
                event.kind === 'report'
                  ? `Report: ${event.tool}`
                  : event.kind === 'read'
                    ? `Read: ${event.tool}`
                    : `Write: ${event.tool}`,
              summary:
                event.kind === 'write' && event.status !== 'policy_approved'
                  ? 'Awaiting approval…'
                  : 'In progress…',
              expanded: false,
              tool: event.tool,
              kind: event.kind,
              args: event.args,
            })
          } else if (event.type === 'tool_result') {
            if (event.tool === 'attach_mcp_resource' && event.ok) capturedUpload = true
            const toolTurn = [...(assistant.subTurns ?? [])]
              .reverse()
              .find((turn) => turn.tool === event.tool && turn.summary?.endsWith('…'))
            if (toolTurn) {
              toolTurn.summary = toolOutcome(event)
              toolTurn.args = event.args ?? toolTurn.args
            }
            if (event.kind === 'write') {
              // A completed write clears its own approval card (whether it was
              // approved, denied, or auto-timed-out server-side).
              if (event.grantId) {
                pendingApprovals.value = pendingApprovals.value.filter(
                  (a) => a.grantId !== event.grantId,
                )
              }
            }
          } else if (event.type === 'approval_request') {
            if (!pendingApprovals.value.some((a) => a.grantId === event.grantId)) {
              pendingApprovals.value.push(event)
            }
          } else if (event.type === 'subturn_start') {
            // A sub-turn is the agent's working trail, not a message row. Attach
            // it to the current assistant turn as a collapsed bubble (#0053).
            const subTurns = (assistant.subTurns ??= [])
            subTurns.push({
              id: event.id,
              title: event.title,
              summary: null,
              expanded: false,
              text: '',
            })
          } else if (event.type === 'subturn_result') {
            const subTurn = assistant.subTurns?.find((s) => s.id === event.id)
            if (subTurn) subTurn.summary = event.summary
          }
        },
        uploads.map((upload) => upload.id),
        ...(playbookId ? ([playbookId] as const) : []),
      )
      if (stopping.value && sendError == null) {
        sendError = 'This chat turn was cancelled.'
      }
    } catch (err) {
      if (sendError == null && !stopping.value) {
        sendError = err instanceof Error ? err.message : String(err)
      }
      turnMessages.splice(assistantIndex, 1)
      pendingApprovals.value = []
      if (sendError == null && stopping.value) {
        sendError = 'This chat turn was cancelled.'
      }
    } finally {
      streaming.value = false
      streamSessionId.value = null
      streamMessages = null
      activeTurnId.value = null
      streamingElapsedSeconds.value = 0
      stopping.value = false
    }
    // Refresh the list (derived title / recent ordering) without clobbering the
    // error we may have just recorded above.
    await loadSessions()
    if (capturedUpload && activeSessionId.value === sessionId) await refreshMessages()
    if (sendError != null && activeSessionId.value === sessionId)
      error.value = sendError
  }

  /** Cancel the durable turn, then close the browser reader. */
  async function stop(): Promise<void> {
    const sessionId = activeSessionId.value
    const turnId = activeTurnId.value
    if (
      sessionId == null ||
      sessionId !== streamSessionId.value ||
      turnId == null ||
      stopping.value
    )
      return
    stopping.value = true
    try {
      await cancelTurn(sessionId, turnId)
      pendingApprovals.value = []
      closeMessageStream(sessionId)
    } catch (err) {
      stopping.value = false
      error.value = err instanceof Error ? err.message : String(err)
    }
  }

  return {
    sessions,
    activeSessionId,
    playbookDraft,
    reportRequested,
    importRequested,
    messages,
    open,
    loading,
    streaming,
    streamSessionId,
    activeTurnId,
    streamingElapsedSeconds,
    stopping,
    error,
    pendingApprovals,
    approving,
    loadSessions,
    createNewSession,
    removeSession,
    selectSession,
    refreshMessages,
    toggleChat,
    openChat,
    closeChat,
    toggleSearch,
    toggleDataAccess,
    approve,
    deny,
    stop,
    send,
  }
})
