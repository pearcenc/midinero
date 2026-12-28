/**
 * Typed API client for the AI Chat feature (#0044).
 *
 * Session/message CRUD reuse the shared `request` wrapper. `sendMessage` streams
 * the model reply over SSE using a `ReadableStream` reader: it buffers partial
 * chunks (tokens split across reads), splits on blank-line frame boundaries, and
 * dispatches `token` / `done` / `error` events to `onEvent`.
 */
import { jsonInit, request } from './client'
import type {
  ChatMcpApproval,
  ChatMessage,
  ChatSession,
  ChatUpload,
  WebCitation,
} from './types'

export type ToolActivityEvent = {
  type: 'tool'
  tool: string
  kind: 'read' | 'write' | 'search' | 'page_read' | 'report'
  status: string
  args?: Record<string, unknown>
}
export type ApprovalRequestEvent = {
  type: 'approval_request'
  grantId: string
  tool: string
  description: string
  /**
   * Structured change table rendered on the approval card. `columns` are the
   * column headers; each `rows` entry has one cell per column. The backend
   * always sends a table (a single-column, single-row fallback holds the plain
   * `description`), so the card renders the same tabular shape even for one
   * change.
   */
  changes: { columns: string[]; rows: string[][]; selectionIds?: string[] }
  safety_verdict: string
  requires_care?: boolean
  mcp_service?: ChatMcpApproval
  mcp_tool?: string
  mcp_session_id?: number
}
export type ToolResultEvent = {
  type: 'tool_result'
  tool: string
  kind: 'read' | 'write' | 'search' | 'page_read' | 'report'
  ok: boolean
  approved?: boolean
  decision?: string
  error?: string
  args?: Record<string, unknown>
  /** Present on write tool_results so the UI can correlate the completing grant. */
  grantId?: string
  /** Basic transport metadata for an application-provided sandbox input. */
  input?: Record<string, unknown>
  /** Bounded sandbox execution status retained with the activity trail. */
  status?: string
  exit_code?: number | null
  truncated?: boolean
  /** Number of rows returned by a successful SQL financial query. */
  query_result_rows?: number
  render_status?: string
}
export type SubTurnStartEvent = {
  type: 'subturn_start'
  id: string
  title: string
}
export type SubTurnResultEvent = {
  type: 'subturn_result'
  id: string
  title: string
  summary: string
}
export type TurnStartedEvent = { type: 'turn_started'; turn_id: number }
export type HeartbeatEvent = {
  type: 'heartbeat'
  turn_id: number
  elapsed_seconds: number
}
export type ReportUpdatedEvent = {
  type: 'report_updated'
  session_id: number
  revision: number
  title: string | null
}
/** The agent opened the reviewed import on an uploaded statement (#0417). */
export type OpenImportEvent = {
  type: 'open_import'
  session_id: number
  upload_id: number
  name: string
}
export type ChatStreamEvent =
  | OpenImportEvent
  | { type: 'token'; text: string; subturn?: string }
  | {
      type: 'done'
      message_id: number
      content: string
      web_citations?: WebCitation[]
      recovery?: {
        error_code: 'provider_interrupted'
        exception_type: string
        status_code: number | null
      }
    }
  | { type: 'error'; detail: string; error_code?: string }
  | TurnStartedEvent
  | HeartbeatEvent
  | ToolActivityEvent
  | ReportUpdatedEvent
  | ApprovalRequestEvent
  | ToolResultEvent
  | SubTurnStartEvent
  | SubTurnResultEvent

export async function listSessions(): Promise<ChatSession[]> {
  return request('/api/chat/sessions')
}

export async function createSession(): Promise<ChatSession> {
  return request('/api/chat/sessions', jsonInit('POST', {}))
}

export async function updateSession(
  id: number,
  payload: { title?: string | null; search_enabled?: boolean; tools_enabled?: boolean },
): Promise<ChatSession> {
  return request(`/api/chat/sessions/${id}`, jsonInit('PATCH', payload))
}

export async function deleteSession(id: number): Promise<void> {
  return request(`/api/chat/sessions/${id}`, { method: 'DELETE' })
}

export async function listMessages(sessionId: number): Promise<ChatMessage[]> {
  return request(`/api/chat/sessions/${sessionId}/messages`)
}

/** Store files in the chat's workspace under uploads/ (#0413). */
export async function uploadFiles(
  sessionId: number,
  files: File[],
): Promise<ChatUpload[]> {
  const body = new FormData()
  for (const file of files) body.append('files', file, file.name)
  return request(`/api/chat/sessions/${sessionId}/uploads`, { method: 'POST', body })
}

/** Remove an upload that has not been sent with a message (#0414). */
export async function deleteUpload(sessionId: number, uploadId: number): Promise<void> {
  return request(`/api/chat/sessions/${sessionId}/uploads/${uploadId}`, {
    method: 'DELETE',
  })
}

/** Stop the active durable turn after validating its session ownership. */
export async function cancelTurn(sessionId: number, turnId: number): Promise<void> {
  await request(`/api/chat/sessions/${sessionId}/turns/${turnId}/cancel`, {
    method: 'POST',
  })
}

const streamControllers = new Map<number, AbortController>()

/** Close a stream only after its durable turn has been cancelled server-side. */
export function closeMessageStream(sessionId: number): void {
  streamControllers.get(sessionId)?.abort()
}

export type McpChatApprovalScope = 'service' | 'tool'

/** Approve a pending write-grant; the suspended write tool then executes. */
export async function approveGrant(
  grantId: string,
  selectionIds?: string[],
  scope?: McpChatApprovalScope,
): Promise<void> {
  await request(
    `/api/chat/grants/${grantId}/approved`,
    selectionIds || scope
      ? jsonInit('POST', {
          selection_ids: selectionIds,
          approve_for_chat: scope === 'service' || undefined,
          approve_tool_for_chat: scope === 'tool' || undefined,
        })
      : { method: 'POST' },
  )
}

export async function revokeMcpApproval(
  sessionId: number,
  serviceId: string,
  tool?: string | null,
): Promise<void> {
  const query = tool ? `?${new URLSearchParams({ tool })}` : ''
  await request(`/api/chat/sessions/${sessionId}/mcp-approvals/${serviceId}${query}`, {
    method: 'DELETE',
  })
}

/** Deny a pending write-grant; the write tool reports "not approved". */
export async function denyGrant(grantId: string): Promise<void> {
  await request(`/api/chat/grants/${grantId}/denied`, { method: 'POST' })
}

/** Post a message and stream the assistant reply as SSE events. */
export async function sendMessage(
  sessionId: number,
  content: string,
  onEvent: (event: ChatStreamEvent) => void,
  uploadIds: number[] = [],
): Promise<void> {
  const controller = new AbortController()
  streamControllers.set(sessionId, controller)
  let resp: Response
  try {
    resp = await fetch(`/api/chat/sessions/${sessionId}/messages`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content, upload_ids: uploadIds }),
      signal: controller.signal,
    })
  } catch (err) {
    if (streamControllers.get(sessionId) === controller)
      streamControllers.delete(sessionId)
    throw err
  }
  if (!resp.ok) {
    if (streamControllers.get(sessionId) === controller)
      streamControllers.delete(sessionId)
    let detail = resp.statusText
    try {
      const body = (await resp.json()) as { detail?: unknown }
      if (body.detail != null) {
        detail =
          typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
      }
    } catch {
      // non-JSON error body; keep the status text
    }
    throw new Error(detail)
  }
  if (!resp.body) {
    if (streamControllers.get(sessionId) === controller)
      streamControllers.delete(sessionId)
    throw new Error('response body missing')
  }

  const reader = resp.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      let sep: number
      // Each SSE frame is `data: <json>` terminated by a blank line. Tokens can be
      // split across reads, so accumulate until a full frame boundary appears.
      while ((sep = buffer.indexOf('\n\n')) !== -1) {
        const frame = buffer.slice(0, sep)
        buffer = buffer.slice(sep + 2)
        const dataLine = frame.split('\n').find((line) => line.startsWith('data: '))
        if (!dataLine) continue
        try {
          onEvent(JSON.parse(dataLine.slice('data: '.length)) as ChatStreamEvent)
        } catch {
          // ignore a malformed frame rather than failing the whole stream
        }
      }
    }
  } finally {
    if (streamControllers.get(sessionId) === controller)
      streamControllers.delete(sessionId)
  }
}
