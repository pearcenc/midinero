import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import type { ChatMessage, ChatSession } from '@/api/types'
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
import { useChatStore } from '@/stores/chat'

vi.mock('@/api/chat', () => ({
  approveGrant: vi.fn(),
  cancelTurn: vi.fn(),
  closeMessageStream: vi.fn(),
  createSession: vi.fn(),
  deleteSession: vi.fn(),
  denyGrant: vi.fn(),
  listMessages: vi.fn(),
  listSessions: vi.fn(),
  sendMessage: vi.fn(),
  updateSession: vi.fn(),
}))

const session = (over: Partial<ChatSession> = {}): ChatSession => ({
  id: 5,
  title: 'My chat',
  search_enabled: false,
  search_available: true,
  search_unavailable_reason: null,
  tools_enabled: false,
  created_at: '2026-08-21T00:00:00Z',
  updated_at: '2026-08-21T00:00:00Z',
  ...over,
})

const userMsg = (id: number, content: string): ChatMessage => ({
  id,
  role: 'user',
  content,
  created_at: '2026-08-21T00:00:00Z',
})

describe('chat store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetAllMocks()
  })

  it('loadSessions stores the session list', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    const store = useChatStore()
    await store.loadSessions()
    expect(listSessions).toHaveBeenCalledTimes(1)
    expect(store.sessions).toHaveLength(1)
    expect(store.sessions[0].title).toBe('My chat')
  })

  it('createNewSession opens the panel with the reason when the server refuses', async () => {
    vi.mocked(createSession).mockRejectedValue(
      new Error('AI chat is not configured: no Codex profile'),
    )
    const store = useChatStore()
    expect(await store.createNewSession()).toBeNull()
    expect(store.open).toBe(true)
    expect(store.error).toContain('not configured')
    expect(store.activeSessionId).toBeNull()
  })

  it('createNewSession creates, reloads the list, and opens the panel', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(createSession).mockResolvedValue(session({ id: 5 }))
    const store = useChatStore()
    const created = await store.createNewSession()
    expect(created!.id).toBe(5)
    expect(listSessions).toHaveBeenCalled()
    expect(store.sessions).toHaveLength(1)
    expect(store.activeSessionId).toBe(5)
    expect(store.open).toBe(true)
    expect(store.messages).toEqual([])
  })

  it('toggles / opens / closes the panel state', async () => {
    const store = useChatStore()
    expect(store.open).toBe(false)
    store.toggleChat()
    expect(store.open).toBe(true)
    store.closeChat()
    expect(store.open).toBe(false)
    store.toggleChat()
    expect(store.open).toBe(true)
  })

  it('removeSession deletes, clears the active session, and reloads', async () => {
    vi.mocked(deleteSession).mockResolvedValue(undefined)
    vi.mocked(listSessions).mockResolvedValue([session({ id: 6 })])
    const store = useChatStore()
    store.sessions = [session(), session({ id: 6 })]
    store.activeSessionId = 5
    store.messages = [userMsg(1, 'hi')]
    await store.removeSession(5)
    expect(deleteSession).toHaveBeenCalledWith(5)
    expect(store.activeSessionId).toBeNull()
    expect(store.messages).toEqual([])
    expect(store.sessions).toEqual([session({ id: 6 })])
  })

  it('selectSession loads that session’s messages', async () => {
    vi.mocked(listMessages).mockResolvedValue([userMsg(1, 'hi'), userMsg(2, 'yo')])
    const store = useChatStore()
    await store.selectSession(5)
    expect(listMessages).toHaveBeenCalledWith(5)
    expect(store.activeSessionId).toBe(5)
    expect(store.messages).toHaveLength(2)
  })

  it('toggleSearch patches the session and reflects it locally', async () => {
    vi.mocked(updateSession).mockResolvedValue(session({ search_enabled: true }))
    const store = useChatStore()
    store.sessions = [session()]
    store.activeSessionId = 5
    await store.toggleSearch(true)
    expect(updateSession).toHaveBeenCalledWith(5, { search_enabled: true })
    expect(store.sessions[0].search_enabled).toBe(true)
  })

  it('toggleDataAccess patches tools_enabled and reflects it locally', async () => {
    vi.mocked(updateSession).mockResolvedValue(session({ tools_enabled: true }))
    const store = useChatStore()
    store.sessions = [session()]
    store.activeSessionId = 5
    await store.toggleDataAccess(true)
    expect(updateSession).toHaveBeenCalledWith(5, { tools_enabled: true })
    expect(store.sessions[0].tools_enabled).toBe(true)
  })

  it('surfaces an approval_request as a pending approval', async () => {
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({
        type: 'approval_request',
        grantId: 'g1',
        tool: 'create_ledger_entry',
        description: 'Create a ledger entry — Rent 33.00',
        changes: {
          columns: ['Change'],
          rows: [['Create a ledger entry — Rent 33.00']],
        },
        safety_verdict: 'allow',
        requires_care: false,
      })
      // No tool_result yet: the write is still awaiting the user's decision.
    })
    const store = useChatStore()
    store.activeSessionId = 5
    await store.send('record it')
    expect(store.pendingApprovals).toHaveLength(1)
    expect(store.pendingApprovals[0]).toMatchObject({
      type: 'approval_request',
      grantId: 'g1',
      tool: 'create_ledger_entry',
      safety_verdict: 'allow',
    })
    expect(store.pendingApprovals[0].description).toContain('Rent 33.00')
    // Approving from the card resolves the grant and clears that pending state.
    vi.mocked(approveGrant).mockResolvedValue(undefined)
    await store.approve(store.pendingApprovals[0])
    expect(approveGrant).toHaveBeenCalledWith('g1')
    expect(store.pendingApprovals).toEqual([])
  })

  it('queues simultaneous approval_requests and resolves each independently', async () => {
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      // Two parallel gated writes surface two approval cards (the pre-fix single
      // slot would have let the second overwrite the first).
      onEvent({
        type: 'approval_request',
        grantId: 'g1',
        tool: 'create_labels',
        description: 'Create 2 label(s)',
        changes: { columns: ['Label'], rows: [['groceries'], ['books']] },
        safety_verdict: 'allow',
      })
      onEvent({
        type: 'approval_request',
        grantId: 'g2',
        tool: 'set_labels_batch',
        description: 'Set the label on 1 ledger entry',
        changes: { columns: ['Change'], rows: [['Set the label on 1 ledger entry']] },
        safety_verdict: 'allow',
      })
    })
    const store = useChatStore()
    store.activeSessionId = 5
    await store.send('create labels and label it')
    expect(store.pendingApprovals.map((a) => a.grantId)).toEqual(['g1', 'g2'])
    vi.mocked(approveGrant).mockResolvedValue(undefined)
    vi.mocked(denyGrant).mockResolvedValue(undefined)
    // Approve only the second card; the first stays pending.
    await store.approve(store.pendingApprovals[1])
    expect(approveGrant).toHaveBeenCalledWith('g2')
    expect(store.pendingApprovals.map((a) => a.grantId)).toEqual(['g1'])
    // Deny the remaining first card.
    await store.deny(store.pendingApprovals[0])
    expect(denyGrant).toHaveBeenCalledWith('g1')
    expect(store.pendingApprovals).toEqual([])
  })

  it('drops an approval card when its write tool_result resolves (incl. timeout)', async () => {
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({
        type: 'approval_request',
        grantId: 'g1',
        tool: 'create_labels',
        description: 'Create 2 label(s)',
        changes: { columns: ['Label'], rows: [['groceries']] },
        safety_verdict: 'allow',
      })
      // The write was never clicked and timed out server-side; the tool_result
      // must clear its card so the queue does not leak a stale approval.
      onEvent({
        type: 'tool_result',
        tool: 'create_labels',
        kind: 'write',
        ok: false,
        approved: false,
        decision: 'timeout',
        grantId: 'g1',
      })
      onEvent({ type: 'done', message_id: 1, content: 'not approved' })
    })
    const store = useChatStore()
    store.activeSessionId = 5
    await store.send('create labels')
    expect(store.pendingApprovals).toEqual([])
  })

  it('approve()/deny() resolve a pending grant via the API', async () => {
    vi.mocked(approveGrant).mockResolvedValue(undefined)
    vi.mocked(denyGrant).mockResolvedValue(undefined)
    const store = useChatStore()
    const g2 = {
      type: 'approval_request' as const,
      grantId: 'g2',
      tool: 'create_ledger_entry',
      description: 'Create a ledger entry',
      changes: { columns: ['Change'], rows: [['Create a ledger entry']] },
      safety_verdict: 'allow',
    }
    store.pendingApprovals = [g2]
    await store.approve(store.pendingApprovals[0])
    expect(approveGrant).toHaveBeenCalledWith('g2')
    expect(store.pendingApprovals).toEqual([])

    const g3 = {
      type: 'approval_request' as const,
      grantId: 'g3',
      tool: 'create_ledger_entry',
      description: 'Create a ledger entry',
      changes: { columns: ['Change'], rows: [['Create a ledger entry']] },
      safety_verdict: 'allow',
    }
    store.pendingApprovals = [g3]
    await store.deny(store.pendingApprovals[0])
    expect(denyGrant).toHaveBeenCalledWith('g3')
    expect(store.pendingApprovals).toEqual([])
  })

  it('puts tool activity in a collapsed work bubble with its outcome', async () => {
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({
        type: 'tool',
        tool: 'query_financial_data',
        kind: 'read',
        status: 'start',
        args: { account_id: 7 },
      })
      onEvent({
        type: 'tool_result',
        tool: 'query_financial_data',
        kind: 'read',
        ok: true,
        args: { account_id: 7 },
      })
      onEvent({ type: 'done', message_id: 1, content: 'ok' })
    })
    const store = useChatStore()
    store.activeSessionId = 5
    await store.send('read ledger')
    const work = store.messages.at(-1)?.subTurns?.[0]
    expect(work).toMatchObject({
      title: 'Read: query_financial_data',
      summary: 'Completed',
      expanded: false,
      args: { account_id: 7 },
    })
  })

  it('shows the returned row count in a live SQL query bubble', async () => {
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({
        type: 'tool',
        tool: 'query_financial_data',
        kind: 'read',
        status: 'start',
      })
      onEvent({
        type: 'tool_result',
        tool: 'query_financial_data',
        kind: 'read',
        ok: true,
        query_result_rows: 2,
      })
      onEvent({ type: 'done', message_id: 1, content: 'ok' })
    })
    const store = useChatStore()
    store.activeSessionId = 5
    await store.send('run a query')
    expect(store.messages.at(-1)?.subTurns?.[0]?.summary).toBe('Completed (2 rows)')
  })

  it('rebuilds the same ordered collapsed work trail after reload', async () => {
    vi.mocked(listMessages).mockResolvedValue([
      {
        id: 8,
        role: 'assistant',
        content: 'Final answer only.',
        created_at: '2026-08-21T00:00:00Z',
        activity: [
          {
            type: 'subturn',
            title: 'Working',
            summary: 'Checking dining transactions',
            text: 'I will check the ledger.',
          },
          {
            type: 'tool_result',
            tool: 'query_financial_data',
            kind: 'read',
            ok: true,
            query_result_rows: 1,
            args: { account_id: 7 },
          },
          { type: 'tool_result', tool: 'web_search', kind: 'read', ok: false },
        ],
      },
    ])
    const store = useChatStore()
    await store.selectSession(5)
    expect(store.messages[0].content).toBe('Final answer only.')
    expect(store.messages[0].subTurns).toEqual([
      expect.objectContaining({
        title: 'Working',
        text: 'I will check the ledger.',
        expanded: false,
      }),
      expect.objectContaining({
        title: 'Read: query_financial_data',
        summary: 'Completed (1 row)',
        args: { account_id: 7 },
      }),
      expect.objectContaining({ title: 'Read: web_search', summary: 'Failed' }),
    ])
  })

  it('send appends the user message and streams tokens into the assistant bubble', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({ type: 'token', text: 'Hel' })
      onEvent({ type: 'token', text: 'lo' })
      onEvent({ type: 'done', message_id: 99, content: 'Hello' })
    })
    const store = useChatStore()
    store.activeSessionId = 5
    await store.send('hi')
    expect(sendMessage).toHaveBeenCalledWith(5, 'hi', expect.any(Function), [])
    const last = store.messages[store.messages.length - 1]
    expect(last.role).toBe('assistant')
    expect(last.content).toBe('Hello')
    expect(last.id).toBe(99)
    expect(store.streaming).toBe(false)
  })

  it('send surfaces an error event and drops the empty assistant bubble', async () => {
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({ type: 'error', detail: 'Web search failed: boom' })
    })
    const store = useChatStore()
    store.activeSessionId = 5
    await store.send('hi')
    expect(store.error).toBe('Web search failed: boom')
    expect(store.messages.filter((m) => m.role === 'assistant')).toHaveLength(0)
  })

  it('send throws if the API call fails (non-2xx)', async () => {
    vi.mocked(sendMessage).mockRejectedValue(new Error('503 not configured'))
    const store = useChatStore()
    store.activeSessionId = 5
    await store.send('hi')
    expect(store.error).toBe('503 not configured')
    expect(store.messages.filter((m) => m.role === 'assistant')).toHaveLength(0)
  })

  it('stops a durable turn before closing its stream', async () => {
    let release!: () => void
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({ type: 'turn_started', turn_id: 42 })
      await new Promise<void>((resolve) => {
        release = resolve
      })
    })
    vi.mocked(cancelTurn).mockResolvedValue(undefined)
    const store = useChatStore()
    store.activeSessionId = 5
    const sending = store.send('slow request')
    await Promise.resolve()

    await store.stop()
    expect(cancelTurn).toHaveBeenCalledWith(5, 42)
    expect(closeMessageStream).toHaveBeenCalledWith(5)
    release()
    await sending
    expect(store.error).toBe('This chat turn was cancelled.')
  })

  it('collects subturn_* frames as subTurns on ONE assistant row (not two)', async () => {
    // Two fabricated Working bubbles from a direct turn; no live model is involved.
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({ type: 'subturn_start', id: 's1', title: 'Search: truck price' })
      onEvent({
        type: 'subturn_result',
        id: 's1',
        title: 'Search: truck price',
        summary: '3 results',
      })
      onEvent({ type: 'subturn_start', id: 's2', title: 'Write: ledger entry' })
      onEvent({
        type: 'subturn_result',
        id: 's2',
        title: 'Write: ledger entry',
        summary: 'approved',
      })
      onEvent({ type: 'done', message_id: 99, content: 'Here is your answer.' })
    })
    const store = useChatStore()
    store.activeSessionId = 5
    await store.send('look it up and record it')
    // Exactly one assistant message row — sub-turns are bubbles, not rows.
    const assistants = store.messages.filter((m) => m.role === 'assistant')
    expect(assistants).toHaveLength(1)
    const turn = assistants[0]
    expect(turn.content).toBe('Here is your answer.')
    expect(turn.id).toBe(99)
    expect(turn.subTurns).toHaveLength(2)
    expect(turn.subTurns![0]).toMatchObject({
      id: 's1',
      title: 'Search: truck price',
      summary: '3 results',
      expanded: false,
    })
    expect(turn.subTurns![1]).toMatchObject({
      id: 's2',
      title: 'Write: ledger entry',
      summary: 'approved',
      expanded: false,
    })
  })

  it('keeps subTurns attached across done and marks a start with no summary yet', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({ type: 'subturn_start', id: 's1', title: 'Read: forecast' })
      onEvent({ type: 'done', message_id: 7, content: 'Answer' })
    })
    const store = useChatStore()
    store.activeSessionId = 5
    await store.send('forecast')
    const turn = store.messages[store.messages.length - 1]
    expect(turn.role).toBe('assistant')
    expect(turn.id).toBe(7)
    expect(turn.subTurns).toHaveLength(1)
    // Summary arrives only on the subturn_result frame; until then it is null.
    expect(turn.subTurns![0]).toMatchObject({ id: 's1', summary: null })
  })

  it('routes sub-turn-scoped tokens into the bubble text, not the answer', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({ type: 'subturn_start', id: 's1', title: 'Search: national avg' })
      onEvent({ type: 'token', subturn: 's1', text: 'sample ' })
      onEvent({ type: 'token', text: 'Answer' }) // main answer token
      onEvent({ type: 'token', subturn: 's1', text: 'result' })
      onEvent({ type: 'subturn_result', id: 's1', title: 'x', summary: '1 result' })
      onEvent({ type: 'done', message_id: 99, content: 'Answer' })
    })
    const store = useChatStore()
    store.activeSessionId = 5
    await store.send('go')
    const turn = store.messages[store.messages.length - 1]
    // Sub-turn tokens accumulated on the bubble's live text, not the reply.
    expect(turn.subTurns![0].text).toBe('sample result')
    expect(turn.content).toBe('Answer')
  })

  it('keeps optimistic messages and approvals when the live feed refreshes during a turn', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    let finish!: () => void
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({
        type: 'approval_request',
        grantId: 'pending-grant',
        tool: 'update_ledger_entry',
        description: 'Review update',
        changes: { columns: ['Change'], rows: [['Update']] },
        safety_verdict: 'safe',
      })
      await new Promise<void>((resolve) => {
        finish = resolve
      })
      onEvent({ type: 'done', message_id: 1, content: 'ok' })
    })
    const store = useChatStore()
    store.activeSessionId = 5
    const sending = store.send('update it')
    await store.refreshMessages()
    expect(listMessages).not.toHaveBeenCalled()
    expect(store.messages[0].content).toBe('update it')
    expect(store.pendingApprovals[0].grantId).toBe('pending-grant')
    finish()
    await sending
  })
})

it('keeps a recovered answer and its interruption notice after reload', async () => {
  setActivePinia(createPinia())
  vi.mocked(listSessions).mockResolvedValue([session()])
  const content = 'The model provider was interrupted. Completed result: 123.45.'
  vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
    onEvent({ type: 'token', text: 'Incomplete claim' })
    onEvent({
      type: 'done',
      message_id: 99,
      content,
      recovery: {
        error_code: 'provider_interrupted',
        exception_type: 'RemoteProtocolError',
        status_code: null,
      },
    })
  })
  const store = useChatStore()
  store.activeSessionId = 5
  await store.send('Spending?')
  expect(store.messages.at(-1)?.content).toBe(content)
  expect(store.messages.at(-1)?.subTurns?.at(-1)?.title).toBe('Provider interrupted')
  expect(store.error).toBeNull()
  vi.mocked(listMessages).mockResolvedValue([
    {
      id: 99,
      role: 'assistant',
      content,
      created_at: '2026-10-15T00:00:00Z',
      activity: [{ type: 'provider_failure' }],
    },
  ])
  await store.selectSession(5)
  expect(store.messages[0].content).toBe(content)
  expect(store.messages[0].subTurns?.[0]).toMatchObject({
    title: 'Provider interrupted',
    summary: 'Completed results saved; task may be incomplete.',
  })
})

it('report work is autonomous and a missing render is not shown as verified', async () => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
  vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
    onEvent({
      type: 'tool',
      tool: 'report_write',
      kind: 'report',
      status: 'start',
      args: { content_bytes: 200 },
    })
    onEvent({
      type: 'tool_result',
      tool: 'report_write',
      kind: 'report',
      ok: true,
      render_status: 'not_rendered',
    })
    onEvent({ type: 'done', message_id: 1, content: 'Saved' })
  })
  const store = useChatStore()
  store.activeSessionId = 5
  await store.send('Make a report')
  expect(store.messages.at(-1)?.subTurns?.[0]).toMatchObject({
    title: 'Report: report_write',
    summary: 'Saved; render not verified',
    args: { content_bytes: 200 },
  })
  expect(store.pendingApprovals).toEqual([])
})

it('requests a fresh report render only for the stream and currently selected session', async () => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
  const store = useChatStore()
  store.activeSessionId = 5
  vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
    onEvent({ type: 'report_updated', session_id: 6, revision: 1, title: null })
    expect(store.reportRequested).toBeNull()
    onEvent({ type: 'report_updated', session_id: 5, revision: 1, title: null })
    const first = store.reportRequested?.sequence
    onEvent({ type: 'report_updated', session_id: 5, revision: 1, title: null })
    expect(store.reportRequested?.sequence).toBe((first ?? 0) + 1)
    store.activeSessionId = 6
    onEvent({ type: 'report_updated', session_id: 5, revision: 2, title: null })
    expect(store.reportRequested?.event.revision).toBe(1)
  })
  await store.send('Make a report')
})

it('asks to open the import only for the stream and selected session', async () => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
  const store = useChatStore()
  store.activeSessionId = 5
  vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
    onEvent({ type: 'open_import', session_id: 6, upload_id: 3, name: 'a.qfx' })
    expect(store.importRequested).toBeNull()
    onEvent({ type: 'open_import', session_id: 5, upload_id: 3, name: 'a.qfx' })
    expect(store.importRequested).toEqual({
      type: 'open_import',
      session_id: 5,
      upload_id: 3,
      name: 'a.qfx',
    })
  })
  await store.send('import this')
})

it('keeps a running turn and its approvals with the chat that started it', async () => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
  const store = useChatStore()
  store.activeSessionId = 5
  let finish = () => {}
  let emit: Parameters<typeof sendMessage>[2] = () => {}
  vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
    emit = onEvent
    onEvent({ type: 'turn_started', turn_id: 17 })
    await new Promise<void>((resolve) => {
      finish = resolve
    })
  })
  vi.mocked(listMessages).mockResolvedValue([
    {
      id: 12,
      role: 'assistant',
      content: 'Another chat',
      created_at: '2026-01-01T00:00:00Z',
    },
  ])
  const running = store.send('First chat')
  await store.selectSession(6)
  expect(store.messages.map((message) => message.content)).toEqual(['Another chat'])
  emit({
    type: 'approval_request',
    grantId: 'waiting',
    tool: 'browser_click',
    description: 'Review click',
    changes: { columns: ['Tool'], rows: [['browser_click']] },
    safety_verdict: 'allow',
    mcp_session_id: 5,
  })
  await store.stop()
  expect(cancelTurn).not.toHaveBeenCalled()
  await store.selectSession(5)
  expect(store.pendingApprovals[0]?.grantId).toBe('waiting')
  expect(store.messages[0]?.content).toBe('First chat')
  emit({ type: 'done', message_id: 15, content: 'First chat finished' })
  finish()
  await running
  expect(store.messages.at(-1)?.content).toBe('First chat finished')
})
