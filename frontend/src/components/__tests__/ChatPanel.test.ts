import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia, type Pinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import ChatPanel from '@/components/ChatPanel.vue'
import {
  approveGrant,
  deleteUpload,
  listMessages,
  listSessions,
  getToolPolicies,
  setToolPolicy,
  sendMessage,
  updateSession,
  uploadFiles,
  type ChatStreamEvent,
} from '@/api/chat'
import { useDataSyncStore } from '@/stores/dataSync'
import { useChatStore } from '@/stores/chat'
import type { ChatMessage, ChatSession, ChatUpload } from '@/api/types'
import { listPlaybookDrafts, listPlaybooks, type PlaybookDraft } from '@/api/playbooks'

vi.mock('@/api/chat', () => ({
  approveGrant: vi.fn(),
  createSession: vi.fn(),
  deleteSession: vi.fn(),
  denyGrant: vi.fn(),
  listMessages: vi.fn(),
  listSessions: vi.fn(),
  getToolPolicies: vi.fn(),
  setToolPolicy: vi.fn(),
  sendMessage: vi.fn(),
  updateSession: vi.fn(),
  uploadFiles: vi.fn(),
  deleteUpload: vi.fn(),
}))

vi.mock('@/api/playbooks', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/playbooks')>()),
  listPlaybooks: vi.fn(),
  listPlaybookDrafts: vi.fn(),
}))

const upload = (over: Partial<ChatUpload> = {}): ChatUpload => ({
  id: 41,
  session_id: 5,
  message_id: null,
  name: 'receipt.png',
  path: '/workspace/uploads/receipt.png',
  media_type: 'image/png',
  size_bytes: 2048,
  sha256: 'a'.repeat(64),
  importable: null,
  in_sandbox: true,
  sandbox_notice: null,
  created_at: '2026-10-27T00:00:00Z',
  ...over,
})

async function pick(wrapper: VueWrapper, ...files: File[]): Promise<void> {
  const input = wrapper.find('[data-test="chat-file-input"]')
  Object.defineProperty(input.element, 'files', { value: files, configurable: true })
  await input.trigger('change')
}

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

/**
 * Mount the panel (it no longer reads a route — session selection is store
 * driven). Returns the live chat store so tests can `openChat(id)`.
 */
async function mountPanel(): Promise<{
  wrapper: VueWrapper
  store: ReturnType<typeof useChatStore>
  pinia: Pinia
}> {
  const pinia = createPinia()
  setActivePinia(pinia)
  const wrapper = mount(ChatPanel, { global: { plugins: [pinia] } })
  await flushPromises()
  const store = useChatStore()
  return { wrapper, store, pinia }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
})

describe('ChatPanel', () => {
  it('has no global tool-activity indicator', async () => {
    vi.mocked(listSessions).mockResolvedValue([])
    const { wrapper } = await mountPanel()
    expect(wrapper.find('[data-test="tool-activity"]').exists()).toBe(false)
  })
  it('renders a 100%-height panel root with the chat test id', async () => {
    vi.mocked(listSessions).mockResolvedValue([])
    const { wrapper } = await mountPanel()
    const root = wrapper.find('[data-test="chat-panel"]')
    expect(root.exists()).toBe(true)
    // `.chat-panel` is styled height:100% so the panel fills the app shell
    // column (AC.1). The open/closed width is controlled by App.vue.
    expect(root.classes()).toContain('chat-panel')
  })

  it('renders the message list and input for an active session', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(listMessages).mockResolvedValue([
      { id: 1, role: 'user', content: 'hi', created_at: 't' },
      { id: 2, role: 'assistant', content: 'hello', created_at: 't' },
    ] as ChatMessage[])
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    expect(wrapper.find('[data-test="chat-messages"]').exists()).toBe(true)
    expect(wrapper.findAll('[data-test="chat-message-user"]')).toHaveLength(1)
    expect(wrapper.findAll('[data-test="chat-message-assistant"]')).toHaveLength(1)
    expect(wrapper.find('[data-test="chat-input"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="chat-send"]').exists()).toBe(true)
  })

  it('shows the empty state when there is no active session', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    const { wrapper } = await mountPanel()
    expect(wrapper.find('[data-test="chat-empty"]').exists()).toBe(true)
  })

  it('does not render a close button in the chat header', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(listMessages).mockResolvedValue([])
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    expect(wrapper.find('[data-test="chat-close"]').exists()).toBe(false)
  })

  it('streams tokens into the assistant bubble on send', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(listMessages).mockResolvedValue([])
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({ type: 'token', text: 'Hel' })
      onEvent({ type: 'token', text: 'lo' })
      onEvent({ type: 'done', message_id: 99, content: 'Hello' })
    })
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    await wrapper.find('[data-test="chat-input"]').setValue('hi')
    await wrapper.find('[data-test="chat-send"]').trigger('click')
    await flushPromises()
    const assistant = [...wrapper.findAll('[data-test="chat-message-assistant"]')].pop()
    expect(assistant!.text()).toContain('Hello')
    expect(sendMessage).toHaveBeenCalledWith(5, 'hi', expect.any(Function), [])
  })

  it('shows a chip per attached file: uploading, then ready or refused', async () => {
    vi.mocked(listSessions).mockResolvedValue([session({ tools_enabled: true })])
    vi.mocked(listMessages).mockResolvedValue([])
    let finish: (value: ChatUpload[]) => void = () => undefined
    vi.mocked(uploadFiles)
      .mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)))
      .mockRejectedValueOnce(
        new Error(
          'big.csv is 30,000,000 bytes; one upload may be at most 20,000,000 bytes',
        ),
      )
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    await pick(
      wrapper,
      new File(['x'], 'receipt.png', { type: 'image/png' }),
      new File(['y'], 'big.csv'),
    )
    await flushPromises()
    const chips = () => wrapper.findAll('[data-test="upload-chip"]')
    expect(chips().map((c) => c.attributes('data-status'))).toEqual([
      'uploading',
      'refused',
    ])
    expect(chips()[1]!.find('[data-test="upload-chip-error"]').text()).toContain(
      'at most 20,000,000 bytes',
    )
    // Sending waits for the upload to finish.
    expect(wrapper.find('[data-test="chat-send"]').attributes('disabled')).toBeDefined()
    finish([upload()])
    await flushPromises()
    expect(chips()[0]!.attributes('data-status')).toBe('ready')
    expect(chips()[0]!.text()).toContain('2.0 KB')
    expect(wrapper.find('[data-test="attachments-need-data-access"]').exists()).toBe(
      false,
    )
  })

  it('removes an attachment before send and deletes the stored file', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(listMessages).mockResolvedValue([])
    vi.mocked(uploadFiles).mockResolvedValue([upload()])
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    await pick(wrapper, new File(['x'], 'receipt.png'))
    await flushPromises()
    expect(wrapper.find('[data-test="attachments-need-data-access"]').exists()).toBe(
      true,
    )
    await wrapper.find('[data-test="upload-chip-remove"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="upload-chip"]').exists()).toBe(false)
    expect(deleteUpload).toHaveBeenCalledWith(5, 41)
  })

  it('sends a message of attachments alone and keeps the chip on it', async () => {
    vi.mocked(listSessions).mockResolvedValue([session({ tools_enabled: true })])
    vi.mocked(listMessages).mockResolvedValue([])
    vi.mocked(uploadFiles).mockResolvedValue([upload()])
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({ type: 'done', message_id: 99, content: 'A receipt.' })
    })
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    expect(wrapper.find('[data-test="chat-send"]').attributes('disabled')).toBeDefined()
    await pick(wrapper, new File(['x'], 'receipt.png'))
    await flushPromises()
    await wrapper.find('[data-test="chat-send"]').trigger('click')
    await flushPromises()
    expect(sendMessage).toHaveBeenCalledWith(5, '', expect.any(Function), [41])
    expect(wrapper.find('[data-test="chat-attachments"]').exists()).toBe(false)
    const user = wrapper.find('[data-test="chat-message-user"]')
    expect(user.find('[data-test="upload-chip-name"]').text()).toBe('receipt.png')
    expect(user.find('[data-test="upload-chip-remove"]').exists()).toBe(false)
  })

  it('shows the chips of a sent message from history, with a Pyvisor notice', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(listMessages).mockResolvedValue([
      {
        id: 1,
        role: 'user',
        content: '',
        created_at: 't',
        uploads: [
          upload({
            message_id: 1,
            name: 'data.csv',
            media_type: 'text/csv',
            in_sandbox: false,
            sandbox_notice: 'data files need the local sandbox',
          }),
        ],
      },
    ] as ChatMessage[])
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    const chip = wrapper.find(
      '[data-test="chat-message-uploads"] [data-test="upload-chip"]',
    )
    expect(chip.attributes('data-status')).toBe('sent')
    expect(chip.find('[data-test="upload-chip-notice"]').text()).toContain(
      'local sandbox',
    )
  })

  it('refreshes saved attachment metadata for a sandbox change and leaves the composer intact', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    const sent: ChatMessage = {
      id: 1,
      role: 'user',
      content: 'Sent',
      created_at: 't',
      uploads: [upload({ message_id: 1, name: 'data.csv' })],
    }
    vi.mocked(listMessages).mockResolvedValue([sent])
    const { wrapper, store } = await mountPanel()
    const sync = useDataSyncStore()
    const epoch = 'a'.repeat(32)
    sync.receive(`${epoch}/0/0`)
    store.openChat(5)
    await flushPromises()
    const composer = wrapper.get<HTMLTextAreaElement>('[data-test="chat-input"]')
    await composer.setValue('Unsent follow-up')

    vi.mocked(listMessages).mockResolvedValue([
      {
        ...sent,
        uploads: [
          upload({
            message_id: 1,
            name: 'data.csv',
            in_sandbox: false,
            sandbox_notice: 'Needs the local sandbox',
          }),
        ],
      },
    ])
    sync.receive(`${epoch}/0/1`)
    await flushPromises()
    expect(wrapper.get('[data-test="upload-chip-notice"]').text()).toContain(
      'Needs the local sandbox',
    )
    expect(composer.element.value).toBe('Unsent follow-up')
  })

  it('renders a stored Markdown reply as a table and keeps user Markdown literal', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(listMessages).mockResolvedValue([
      {
        id: 1,
        role: 'user',
        content: '**show a table**',
        created_at: '2026-01-01T00:00:00Z',
      },
      {
        id: 2,
        role: 'assistant',
        content:
          '**Results**\n\n| Category | Spending |\n| --- | ---: |\n| Example | $12.34 |',
        created_at: '2026-01-01T00:00:00Z',
      },
    ])
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    expect(wrapper.findAll('table tbody tr')).toHaveLength(1)
    expect(wrapper.find('table td').text()).toBe('Example')
    expect(wrapper.find('[data-test="chat-message-assistant"] strong').text()).toBe(
      'Results',
    )
    const user = wrapper.find('[data-test="chat-message-user"]')
    expect(user.text()).toContain('**show a table**')
    expect(user.find('strong').exists()).toBe(false)
  })

  it('renders sanitized fenced HTML inside the assistant reply', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(listMessages).mockResolvedValue([])
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({
        type: 'done',
        message_id: 7,
        content:
          'Here is the table:\n```html\n<table><tr><td>A</td></tr></table><script>alert(1)</script>\n```\nAnd a tail.',
      })
    })
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    await wrapper.find('[data-test="chat-input"]').setValue('make a table')
    await wrapper.find('[data-test="chat-send"]').trigger('click')
    await flushPromises()
    // The fenced block becomes a rendered HTML segment containing the table but
    // with the embedded script stripped by sanitization.
    const html = wrapper.find('[data-test="chat-html-segment"] table')
    expect(html.exists()).toBe(true)
    expect(html.html()).toContain('<table')
    expect(html.text()).toContain('A')
    expect(html.html()).not.toContain('<script')
    // Prose before and after the fence renders alongside the table.
    const texts = wrapper.findAll('[data-test="chat-html-segment"]')
    expect(texts.some((t) => t.text().includes('Here is the table'))).toBe(true)
    expect(texts.some((t) => t.text().includes('And a tail'))).toBe(true)
  })

  it('hides an in-progress fenced html block while streaming, then renders it', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(listMessages).mockResolvedValue([])
    let onEventCb!: (e: ChatStreamEvent) => void
    let release!: () => void
    vi.mocked(sendMessage).mockImplementation(
      async (_id, _content, onEvent) =>
        new Promise<void>((resolve) => {
          onEventCb = onEvent
          release = resolve
        }),
    )
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    await wrapper.find('[data-test="chat-input"]').setValue('table')
    await wrapper.find('[data-test="chat-send"]').trigger('click')
    await flushPromises()
    // The opener streams in but the fence is not yet closed.
    onEventCb({ type: 'token', text: 'Here:\n```html\n<table>' })
    await flushPromises()
    const mid = [...wrapper.findAll('[data-test="chat-message-assistant"]')].pop()
    expect(mid!.text()).toContain('Here:')
    // The raw markup of the unclosed block is hidden, never shown as text.
    expect(mid!.text()).not.toContain('<table>')
    expect(mid!.text()).not.toContain('```html')
    // Closing the fence and finishing renders the block as sanitized HTML.
    onEventCb({ type: 'token', text: '<tr><td>A</td></tr>\n```' })
    onEventCb({
      type: 'done',
      message_id: 8,
      content: 'Here:\n```html\n<table><tr><td>A</td></tr></table>\n```',
    })
    release()
    await flushPromises()
    const html = wrapper.find('[data-test="chat-html-segment"] table')
    expect(html.exists()).toBe(true)
    expect(html.text()).toContain('A')
  })

  it('shows the streaming indicator while a reply is in flight', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(listMessages).mockResolvedValue([])
    let release!: () => void
    let onEventCb!: (e: ChatStreamEvent) => void
    vi.mocked(sendMessage).mockImplementation(
      async (_id, _content, onEvent) =>
        new Promise<void>((resolve) => {
          onEventCb = onEvent
          release = resolve
        }),
    )
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    await wrapper.find('[data-test="chat-input"]').setValue('hi')
    await wrapper.find('[data-test="chat-send"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="streaming"]').exists()).toBe(true)
    onEventCb({ type: 'token', text: 'Hi' })
    await flushPromises()
    release()
    await flushPromises()
    expect(wrapper.find('[data-test="streaming"]').exists()).toBe(false)
  })

  it('persists the search toggle on change', async () => {
    vi.mocked(listSessions).mockResolvedValue([session({ search_enabled: false })])
    vi.mocked(listMessages).mockResolvedValue([])
    vi.mocked(updateSession).mockResolvedValue(session({ search_enabled: true }))
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    const toggle = wrapper.find('[data-test="search-toggle"]')
    await toggle.setValue()
    await flushPromises()
    expect(updateSession).toHaveBeenCalledWith(5, { search_enabled: true })
    expect((toggle.element as HTMLInputElement).checked).toBe(true)
  })

  it('disables search, with the reason, when the provider cannot search', async () => {
    vi.mocked(listSessions).mockResolvedValue([
      session({
        search_enabled: true,
        search_available: false,
        search_unavailable_reason:
          "the Codex provider 'Open Source' uses the Chat Completions API, which has no hosted web search",
      }),
    ])
    vi.mocked(listMessages).mockResolvedValue([])
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    const toggle = wrapper.get('[data-test="search-toggle"]')
    expect((toggle.element as HTMLInputElement).disabled).toBe(true)
    expect(wrapper.get('[data-test="search-unavailable"]').text()).toContain(
      'Chat Completions',
    )
  })

  it('persists the data-access toggle on change', async () => {
    vi.mocked(listSessions).mockResolvedValue([session({ tools_enabled: false })])
    vi.mocked(listMessages).mockResolvedValue([])
    vi.mocked(updateSession).mockResolvedValue(session({ tools_enabled: true }))
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    const toggle = wrapper.find('[data-test="data-toggle"]')
    expect(toggle.exists()).toBe(true)
    await toggle.setValue()
    await flushPromises()
    expect(updateSession).toHaveBeenCalledWith(5, { tools_enabled: true })
    expect((toggle.element as HTMLInputElement).checked).toBe(true)
  })

  it('renders an Approve/Deny card and approves a pending grant', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(listMessages).mockResolvedValue([])
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({
        type: 'approval_request',
        grantId: 'g9',
        tool: 'update_ledger_entry',
        description: 'Update entry #5: payee',
        changes: {
          columns: ['Field', 'Before', 'After'],
          rows: [['payee', 'Rent', 'Lease']],
        },
        safety_verdict: 'allow',
        requires_care: true,
      })
    })
    vi.mocked(approveGrant).mockResolvedValue(undefined)
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    await wrapper.find('[data-test="chat-input"]').setValue('record rent')
    await wrapper.find('[data-test="chat-send"]').trigger('click')
    await flushPromises()
    const card = wrapper.find('[data-test="approval-card"]')
    expect(card.exists()).toBe(true)
    // The change list renders as an HTML table with column headers, even for a
    // single change, so it stays consistent across tools.
    const table = wrapper.find('[data-test="approval-table"]')
    expect(table.exists()).toBe(true)
    expect(table.findAll('th').map((t) => t.text())).toEqual([
      'Field',
      'Before',
      'After',
    ])
    expect(table.findAll('td').map((t) => t.text())).toEqual(['payee', 'Rent', 'Lease'])
    expect(wrapper.find('[data-test="approval-description"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="approval-care"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="approval-approve-chat"]').exists()).toBe(false)
    await wrapper.find('[data-test="approval-approve"]').trigger('click')
    await flushPromises()
    expect(approveGrant).toHaveBeenCalledWith('g9')
    expect(wrapper.find('[data-test="approval-card"]').exists()).toBe(false)
  })

  it.each(['service', 'tool'] as const)(
    'approves an MCP %s for this chat and exposes the manager',
    async (scope) => {
      vi.mocked(listSessions).mockResolvedValue([session({ tools_enabled: true })])
      vi.mocked(listMessages).mockResolvedValue([])
      vi.mocked(approveGrant).mockResolvedValue(undefined)
      vi.mocked(getToolPolicies).mockResolvedValue({
        enabled: true,
        services: [],
        builtins: [],
        builtin_revision: '1',
        history: [],
      })
      const { wrapper, store } = await mountPanel()
      await store.openChat(5)
      await flushPromises()
      store.pendingApprovals.push({
        type: 'approval_request',
        grantId: 'browser',
        tool: 'external_mcp_browser_click',
        description: 'Call browser_click on Laptop',
        changes: { columns: ['Tool'], rows: [['browser_click']] },
        safety_verdict: 'allow',
        mcp_service: { id: 'laptop', name: 'Laptop' },
        mcp_tool: 'browser_click',
        mcp_session_id: 5,
      })
      await flushPromises()
      expect(wrapper.get('[data-test="approval-approve"]').text()).toBe('Approve once')
      const button =
        scope === 'tool' ? 'approval-approve-tool' : 'approval-approve-chat'
      await wrapper.get(`[data-test="${button}"]`).trigger('click')
      await flushPromises()
      expect(approveGrant).toHaveBeenCalledWith('browser', undefined, scope)
      await wrapper.get('[aria-label="Tool approvals"]').trigger('click')
      await flushPromises()
      expect(getToolPolicies).toHaveBeenCalledWith(5)
      expect(wrapper.text()).toContain('Tool approvals')
    },
  )

  it('keeps a queued exact-call review and draft while managing tool policies', async () => {
    vi.mocked(listSessions).mockResolvedValue([session({ tools_enabled: true })])
    vi.mocked(listMessages).mockResolvedValue([])
    vi.mocked(getToolPolicies).mockResolvedValue({
      enabled: true,
      builtin_revision: '1',
      builtins: [
        { name: 'get_account', review: false },
        { name: 'open_import', review: false, opens_import_preview: true },
        { name: 'update_ledger_entry', review: true },
      ].map((tool) => ({
        ...tool,
        policy: {
          tool: tool.name,
          mode: tool.review ? 'prompt' : 'always',
          availability: 'available',
          direct: false,
          inherited: false,
          durable_allow: false,
        },
      })),
      history: [],
      services: [
        {
          id: 'laptop',
          name: 'Laptop',
          revision: 'r1',
          exceptions: 1,
          enabled: true,
          policy: {
            tool: null,
            mode: 'always',
            direct: true,
            inherited: false,
            availability: 'unknown',
            durable_allow: true,
          },
          tools: [
            {
              tool: 'browser_click',
              mode: 'prompt',
              direct: true,
              inherited: false,
              availability: 'unavailable',
              durable_allow: false,
            },
            {
              tool: 'browser_snapshot',
              mode: 'always',
              direct: false,
              inherited: true,
              availability: 'unknown',
              durable_allow: false,
            },
          ],
        },
      ],
    })
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    await wrapper.get('textarea').setValue('Keep this draft')
    store.pendingApprovals.push({
      type: 'approval_request',
      grantId: 'pending',
      tool: 'external_click',
      description: 'Review browser click',
      changes: { columns: ['Tool'], rows: [['browser_click']] },
      safety_verdict: 'allow',
      mcp_service: { id: 'laptop', name: 'Laptop' },
      mcp_session_id: 5,
    })
    await wrapper.get('[aria-label="Tool approvals"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('1 exception')
    expect(wrapper.text()).toContain('From service')
    expect(wrapper.text()).toContain('Unavailable')
    const builtins = wrapper.get('[aria-labelledby="builtin-tool-approvals-title"]')
    expect(builtins.isVisible()).toBe(true)
    const write = builtins
      .findAll('fieldset')
      .find((row) => row.get('legend').text() === 'update_ledger_entry')!
    expect(write.findAll('label').map((label) => label.text())).toEqual([
      'Prompt',
      'Allow for session',
      'Always allow',
    ])
    expect(write.get<HTMLInputElement>('input').element.checked).toBe(true)
    await write.findAll('input')[2]!.setValue(true)
    await write.get('button').trigger('click')
    await flushPromises()
    expect(setToolPolicy).toHaveBeenCalledWith(
      5,
      expect.objectContaining({ id: 'builtin', revision: '1' }),
      'update_ledger_entry',
      'always',
    )
    expect(builtins.text()).toContain('Import commit requires separate review')
    expect(wrapper.get('[data-test="approval-list"]').attributes('style')).toContain(
      'display: none',
    )
    await wrapper.get('button[aria-label="Tool approvals"]').trigger('click')
    await flushPromises()
    expect(
      wrapper.get('[data-test="approval-list"]').attributes('style') ?? '',
    ).not.toContain('display: none')
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe(
      'Keep this draft',
    )
    expect(store.pendingApprovals).toHaveLength(1)
  })

  it('keeps another chat’s draft out of the picker while a request is pending or fails', async () => {
    const first = session({ tools_enabled: true })
    const second = session({ id: 6, tools_enabled: true })
    const fromFirst: PlaybookDraft = {
      id: 'draft-a',
      session_id: first.id,
      source_turn_id: 3,
      playbook_id: null,
      base_revision: 0,
      version: 1,
      state: 'draft',
      review_token: null,
      expires_at: '2027-01-01T00:00:00Z',
      evidence: { ready: true, status: 'Ready' },
      body: {
        title: 'First chat draft',
        aliases: [],
        scope: 'Monthly balance',
        procedure: ['Read the balance'],
        success_checks: ['Compare the total'],
        pause_conditions: ['Pause for missing data'],
        references: [],
      },
    }
    let rejectPending!: (reason: Error) => void
    const pending = new Promise<PlaybookDraft[]>((_resolve, reject) => {
      rejectPending = reject
    })
    vi.mocked(listSessions).mockResolvedValue([first, second])
    vi.mocked(listMessages).mockResolvedValue([])
    vi.mocked(listPlaybooks).mockResolvedValue([])
    vi.mocked(listPlaybookDrafts).mockImplementation((chatId) =>
      chatId === first.id ? Promise.resolve([fromFirst]) : pending,
    )

    const { wrapper, store } = await mountPanel()
    await store.selectSession(first.id)
    await wrapper.get('button[aria-label="Playbooks"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[aria-label="Chat playbooks"]').text()).toContain(
      'First chat draft',
    )

    await store.selectSession(second.id)
    await wrapper.get('button[aria-label="Playbooks"]').trigger('click')
    const picker = wrapper.get('[aria-label="Chat playbooks"]')
    expect(picker.text()).not.toContain('First chat draft')
    rejectPending(new Error('Draft listing is unavailable'))
    await flushPromises()
    expect(wrapper.text()).toContain('Draft listing is unavailable')
    expect(picker.text()).not.toContain('First chat draft')
    expect(store.playbookDraft).toBeNull()
  })

  it('requires one explicit file selection with its initiating chat and turn', async () => {
    vi.mocked(listSessions).mockResolvedValue([session({ tools_enabled: true })])
    vi.mocked(listMessages).mockResolvedValue([])
    vi.mocked(approveGrant).mockResolvedValue(undefined)
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    store.pendingApprovals.push({
      type: 'approval_request',
      grantId: 'capture',
      tool: 'attach_mcp_resource',
      approval_kind: 'attachment',
      mcp_session_id: 5,
      turn_id: 11,
      description: 'Attach captured file',
      changes: {
        columns: ['Source', 'File', 'Size', 'Destination'],
        rows: [
          ['Laptop', 'statement.qfx', '1 KB', 'Chat 5'],
          ['Laptop', 'notes.csv', '30 B', 'Chat 5'],
        ],
        selectionIds: ['statement-id', 'notes-id'],
      },
      safety_verdict: 'allow',
    })
    await flushPromises()
    const action = wrapper.get('[data-test="approval-approve"]')
    expect(action.text()).toBe('Attach and review')
    expect(action.attributes('disabled')).toBeDefined()
    await wrapper.get('[aria-label="Select notes.csv"]').setValue(true)
    await action.trigger('click')
    await flushPromises()
    expect(approveGrant).toHaveBeenCalledWith('capture', ['notes-id'], undefined, {
      chat_session_id: 5,
      chat_turn_id: 11,
    })
  })

  it('always exposes batch label names even when its table contains only payees', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(listMessages).mockResolvedValue([])
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({
        type: 'approval_request',
        grantId: 'label-batch',
        tool: 'set_labels_batch',
        description:
          "Batch label change — set 'Food' on entry #7 'Market Square': [none] → Food",
        changes: {
          columns: ['Payee'],
          rows: [['Market Square']],
        },
        safety_verdict: 'allow',
      })
    })

    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    await wrapper.find('[data-test="chat-input"]').setValue('apply those labels')
    await wrapper.find('[data-test="chat-send"]').trigger('click')
    await flushPromises()

    const description = wrapper.get('[data-test="approval-description"]')
    expect(description.text()).toContain("set 'Food'")
    expect(description.text()).toContain('[none] → Food')
    expect(wrapper.get('[data-test="approval-table"]').text()).toContain(
      'Market Square',
    )
  })

  it('selects batch rows by default, allows a subset, and prevents an empty approval', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(listMessages).mockResolvedValue([])
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({
        type: 'approval_request',
        grantId: 'selective',
        tool: 'set_labels_batch',
        description: 'Set labels',
        safety_verdict: 'allow',
        changes: {
          columns: ['Amount', 'Target', 'Before', 'After'],
          rows: [
            ['-$20.00', 'Market', 'Old', 'Food'],
            ['-$500.00', 'Airline', '[none]', 'Travel'],
          ],
          selectionIds: ['opaque-a', 'opaque-b'],
        },
      })
    })
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await wrapper.find('[data-test="chat-input"]').setValue('apply')
    await wrapper.find('[data-test="chat-send"]').trigger('click')
    await flushPromises()
    const boxes = wrapper.findAll('[data-test="approval-selection"]')
    expect(boxes).toHaveLength(2)
    expect(boxes.every((box) => (box.element as HTMLInputElement).checked)).toBe(true)
    await boxes[0].setValue(false)
    await boxes[1].setValue(false)
    expect(
      wrapper.get('[data-test="approval-approve"]').attributes('disabled'),
    ).toBeDefined()
    await boxes[1].setValue(true)
    await wrapper.get('[data-test="approval-approve"]').trigger('click')
    await flushPromises()
    expect(approveGrant).toHaveBeenCalledWith('selective', ['opaque-b'])
  })

  it('renders one Approve/Deny card per queued approval and resolves independently', async () => {
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(listMessages).mockResolvedValue([])
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      onEvent({
        type: 'approval_request',
        grantId: 'ga',
        tool: 'create_labels',
        description: 'Create 2 label(s)',
        changes: {
          columns: ['Label'],
          rows: [['groceries'], ['books']],
        },
        safety_verdict: 'allow',
      })
      onEvent({
        type: 'approval_request',
        grantId: 'gb',
        tool: 'create_labels',
        description: 'Create 1 label(s)',
        changes: {
          columns: ['Label'],
          rows: [['coffee']],
        },
        safety_verdict: 'allow',
      })
    })
    vi.mocked(approveGrant).mockResolvedValue(undefined)
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    await wrapper.find('[data-test="chat-input"]').setValue('create labels')
    await wrapper.find('[data-test="chat-send"]').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('[data-test="approval-card"]')).toHaveLength(2)
    // Approving the second card drops only it; the first remains actionable.
    const cards = wrapper.findAll('[data-test="approval-card"]')
    await cards[1].find('[data-test="approval-approve"]').trigger('click')
    await flushPromises()
    expect(approveGrant).toHaveBeenCalledWith('gb')
    expect(wrapper.findAll('[data-test="approval-card"]')).toHaveLength(1)
  })

  it('renders two fabricated Working bubbles as TWO collapsed bubbles under ONE reply', async () => {
    const events: ChatStreamEvent[] = [
      { type: 'subturn_start', id: 's1', title: 'Search: truck price' },
      {
        type: 'subturn_result',
        id: 's1',
        title: 'Search: truck price',
        summary: '3 results',
      },
      { type: 'subturn_start', id: 's2', title: 'Write: ledger entry' },
      {
        type: 'subturn_result',
        id: 's2',
        title: 'Write: ledger entry',
        summary: 'approved',
      },
      { type: 'done', message_id: 99, content: 'Here is your answer.' },
    ]
    vi.mocked(listSessions).mockResolvedValue([session()])
    vi.mocked(listMessages).mockResolvedValue([])
    vi.mocked(sendMessage).mockImplementation(async (_id, _content, onEvent) => {
      for (const event of events) onEvent(event)
    })
    const { wrapper, store } = await mountPanel()
    await store.openChat(5)
    await flushPromises()
    await wrapper.find('[data-test="chat-input"]').setValue('look it up and record it')
    await wrapper.find('[data-test="chat-send"]').trigger('click')
    await flushPromises()

    const assistant = [
      ...wrapper.findAll('[data-test="chat-message-assistant"]'),
    ].pop()!
    expect(assistant.text()).toContain('Here is your answer.')
    const bubbles = wrapper.findAll('[data-test="subturn-bubble"]')
    expect(bubbles).toHaveLength(2)
    expect(bubbles[0].text()).toContain('Search: truck price')
    expect(bubbles[0].text()).toContain('3 results')
    expect(bubbles[1].text()).toContain('Write: ledger entry')
    expect(bubbles[1].text()).toContain('approved')
    expect(wrapper.findAll('[data-test="subturn-detail"]')).toHaveLength(0)
    await bubbles[0].get('[data-test="subturn-header"]').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('[data-test="subturn-detail"]')).toHaveLength(1)
  })
})

it('renders sanitized, deduplicated web sources beneath an answer', async () => {
  vi.mocked(listSessions).mockResolvedValue([session()])
  vi.mocked(listMessages).mockResolvedValue([
    {
      id: 10,
      role: 'assistant',
      content: 'Decimal documentation',
      created_at: '2026-10-08T12:00:00Z',
      web_citations: [
        {
          url: 'https://docs.python.org/3/library/decimal.html',
          title: '<img onerror="alert(1)">Python docs',
          start_index: 0,
          end_index: 10,
        },
        {
          url: 'https://docs.python.org/3/library/decimal.html',
          title: 'duplicate',
          start_index: 11,
          end_index: 20,
        },
        { url: 'javascript:alert(1)', title: 'unsafe', start_index: 0, end_index: 1 },
      ],
    },
  ])
  const { wrapper, store } = await mountPanel()
  await store.openChat(5)
  await flushPromises()
  const sources = wrapper.get('[data-test="chat-sources"]')
  expect(sources.findAll('a')).toHaveLength(1)
  expect(sources.get('a').attributes('href')).toBe(
    'https://docs.python.org/3/library/decimal.html',
  )
  expect(sources.get('a').attributes('rel')).toBe('noopener noreferrer')
  expect(sources.find('img').exists()).toBe(false)
  expect(sources.text()).toContain('<img onerror="alert(1)">Python docs')
})
