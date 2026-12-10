import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { createSession, listMessages, listSessions } from '@/api/chat'
import type { ChatSession } from '@/api/types'
import { useChatStore } from '@/stores/chat'
import ChatHistoryView from '@/views/ChatHistoryView.vue'

vi.mock('@/api/chat', () => ({
  listSessions: vi.fn(),
  listMessages: vi.fn(),
  createSession: vi.fn(),
  deleteSession: vi.fn(),
  updateSession: vi.fn(),
}))

const session = (id: number, updatedAt: string): ChatSession => ({
  id,
  title: `Chat ${id}`,
  search_enabled: false,
  search_available: true,
  search_unavailable_reason: null,
  tools_enabled: false,
  created_at: updatedAt,
  updated_at: updatedAt,
})

describe('ChatHistoryView', () => {
  beforeEach(() => {
    vi.mocked(listSessions).mockReset()
    vi.mocked(listMessages).mockReset()
    vi.mocked(createSession).mockReset()
    vi.mocked(listMessages).mockResolvedValue([])
  })

  it('renders the complete history newest first and opens a conversation', async () => {
    vi.mocked(listSessions).mockResolvedValue([
      { ...session(1, '2026-08-01T12:00:00Z'), message_count: 2 },
      { ...session(2, '2026-08-03T12:00:00Z'), message_count: 8 },
      { ...session(3, '2026-08-02T12:00:00Z'), message_count: 4 },
    ])
    const pinia = createPinia()
    const wrapper = mount(ChatHistoryView, { global: { plugins: [pinia] } })
    await flushPromises()

    expect(
      wrapper.findAll('[data-test^="history-session-"]').map((row) => row.text()),
    ).toEqual(['Chat 2', 'Chat 3', 'Chat 1'])
    expect(wrapper.findAll('.message-count').map((cell) => cell.text())).toEqual([
      '8',
      '4',
      '2',
    ])
    expect(wrapper.findAll('th').map((heading) => heading.text())).toEqual([
      'Chat',
      'Messages',
      'Created',
      'Last activity',
      'Web search',
      'Data access',
      'Report',
    ])
    await wrapper.get('[data-test="history-session-3"]').trigger('click')
    await flushPromises()
    const store = useChatStore()
    expect(store.open).toBe(true)
    expect(store.activeSessionId).toBe(3)
    expect(listMessages).toHaveBeenCalledWith(3)
  })

  it('shows an empty state', async () => {
    vi.mocked(listSessions).mockResolvedValue([])
    const wrapper = mount(ChatHistoryView, {
      global: { plugins: [createPinia()] },
    })
    await flushPromises()
    expect(wrapper.get('[data-test="empty-history"]').text()).toContain(
      'No chat history',
    )
  })

  it('shows a loading state while history is requested', async () => {
    vi.mocked(listSessions).mockReturnValue(new Promise(() => {}))
    const wrapper = mount(ChatHistoryView, {
      global: { plugins: [createPinia()] },
    })
    await Promise.resolve()
    expect(wrapper.get('[data-test="loading-history"]').text()).toContain(
      'Loading chats',
    )
  })

  it('shows load failures without breaking the page', async () => {
    vi.mocked(listSessions).mockRejectedValue(new Error('history unavailable'))
    const wrapper = mount(ChatHistoryView, {
      global: { plugins: [createPinia()] },
    })
    await flushPromises()
    expect(wrapper.get('[data-test="chat-history-error"]').text()).toContain(
      'history unavailable',
    )
  })

  it('creates a new chat from the history page', async () => {
    vi.mocked(listSessions)
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([session(9, '2026-08-09T12:00:00Z')])
    vi.mocked(createSession).mockResolvedValue(session(9, '2026-08-09T12:00:00Z'))
    const pinia = createPinia()
    const wrapper = mount(ChatHistoryView, { global: { plugins: [pinia] } })
    await flushPromises()
    await wrapper.get('[data-test="new-history-chat"]').trigger('click')
    await flushPromises()

    expect(createSession).toHaveBeenCalledOnce()
    expect(useChatStore().activeSessionId).toBe(9)
    expect(useChatStore().open).toBe(true)
  })
})
