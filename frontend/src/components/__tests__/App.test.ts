import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createPinia } from 'pinia'
import { nextTick } from 'vue'
import { describe, expect, it, vi } from 'vitest'

import App from '@/App.vue'
import { listAccounts } from '@/api/accounts'
import { listSessions } from '@/api/chat'
import { useChatStore } from '@/stores/chat'

vi.mock('@/api/accounts', () => ({
  listAccounts: vi.fn(),
}))

// ChatPanel mounts globally inside the App shell and calls loadSessions() on
// mount; mock the chat API so AC.1/AC.2 run without unhandled network noise.
vi.mock('@/api/chat', () => ({
  listSessions: vi.fn(),
  createSession: vi.fn(),
  deleteSession: vi.fn(),
  listMessages: vi.fn(),
}))

// jsdom here does not expose localStorage; provide an in-memory shim so the
// chat-panel width resize/persistence behavior can be asserted. The app itself
// tolerates a missing storage (it wraps calls in try/catch), but the tests need
// a working implementation to read/write.
const storage = new Map<string, string>()
Object.defineProperty(globalThis, 'localStorage', {
  configurable: true,
  value: {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, String(value)),
    removeItem: (key: string) => storage.delete(key),
  },
})

function mountApp() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/', component: { template: '<div>home</div>' } }],
  })
  const pinia = createPinia()
  const wrapper = mount(App, { global: { plugins: [router, pinia] } })
  return { wrapper, pinia }
}

describe('App', () => {
  it('renders the sidebar and the main router-view area', async () => {
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    vi.mocked(listSessions).mockResolvedValue([])
    const { wrapper } = mountApp()
    await flushPromises()

    expect(wrapper.find('[data-test="sidebar"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="main"]').exists()).toBe(true)
    // The vertical seam between sidebar and main is present.
    expect(wrapper.find('[data-test="vertical-divider"]').exists()).toBe(true)
  })

  it('renders the global chat panel column, collapsed by default (AC.1)', async () => {
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    vi.mocked(listSessions).mockResolvedValue([])
    const { wrapper } = mountApp()
    await flushPromises()

    const container = wrapper.find('[data-test="chat-panel-container"]')
    expect(container.exists()).toBe(true)
    expect(wrapper.find('[data-test="chat-panel"]').exists()).toBe(true)
    expect(container.classes()).not.toContain('open')
  })

  it('the panel container reflects chatStore.open (AC.2)', async () => {
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    vi.mocked(listSessions).mockResolvedValue([])
    const { wrapper } = mountApp()
    await flushPromises()

    const container = wrapper.find('[data-test="chat-panel-container"]')
    const chatStore = useChatStore()
    expect(chatStore.open).toBe(false)

    chatStore.open = true
    await nextTick()
    expect(container.classes()).toContain('open')

    chatStore.open = false
    await nextTick()
    expect(container.classes()).not.toContain('open')
  })

  it('shrinks the panel to the persisted width when open (not just 30%)', async () => {
    localStorage.setItem('midinero.chatPanelWidth', '42')
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    vi.mocked(listSessions).mockResolvedValue([])
    const { wrapper } = mountApp()
    await flushPromises()
    const chatStore = useChatStore()
    chatStore.open = true
    await nextTick()

    const container = wrapper.find('[data-test="chat-panel-container"]')
    expect(container.attributes('style')).toContain('42%')
  })

  it('chat divider resizes the panel and persists the width', async () => {
    localStorage.removeItem('midinero.chatPanelWidth')
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    vi.mocked(listSessions).mockResolvedValue([])
    const { wrapper } = mountApp()
    await flushPromises()

    // Divider is hidden while the chat is closed.
    expect(wrapper.find('[data-test="chat-divider"]').exists()).toBe(false)

    const chatStore = useChatStore()
    chatStore.open = true
    await nextTick()
    const container = wrapper.find('[data-test="chat-panel-container"]')
    const divider = wrapper.find('[data-test="chat-divider"]')
    expect(divider.exists()).toBe(true)

    // Default 30%.
    expect(container.attributes('style')).toContain('30%')

    await divider.trigger('mousedown')
    // jsdom innerWidth is 1024; dragging the divider to clientX=512 gives
    // (1024-512)/1024 = 50%, clamped to MAX_CHAT_WIDTH.
    window.dispatchEvent(new MouseEvent('mousemove', { clientX: 512 }))
    window.dispatchEvent(new MouseEvent('mouseup'))
    await nextTick()

    expect(container.attributes('style')).toContain('50%')
    expect(localStorage.getItem('midinero.chatPanelWidth')).toBe('50')
  })
})
