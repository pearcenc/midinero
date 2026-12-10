import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import AppSidebar from '@/components/AppSidebar.vue'
import { listAccounts } from '@/api/accounts'
import { createSession, deleteSession, listMessages, listSessions } from '@/api/chat'
import { useChatStore } from '@/stores/chat'
import { usePrivacyStore } from '@/stores/privacy'
import type { ChatSession } from '@/api/types'

vi.mock('@/api/accounts', () => ({
  listAccounts: vi.fn(),
}))

vi.mock('@/api/chat', () => ({
  listSessions: vi.fn(),
  createSession: vi.fn(),
  deleteSession: vi.fn(),
  listMessages: vi.fn(),
}))

beforeEach(() => {
  localStorage.clear()
  vi.mocked(listSessions).mockResolvedValue([])
  vi.mocked(listMessages).mockResolvedValue([])
})

const chatSession = (id: number, title: string | null): ChatSession => ({
  id,
  title,
  search_enabled: false,
  search_available: true,
  search_unavailable_reason: null,
  tools_enabled: false,
  created_at: 't',
  updated_at: 't',
})

const accounts = [
  {
    id: 1,
    name: 'Checking',
    kind: 'checking',
    institution_name: null,
    current_balance: '10.00',
  },
  {
    id: 2,
    name: 'Savings',
    kind: 'savings',
    institution_name: null,
    current_balance: '20.00',
  },
  {
    id: 3,
    name: 'Card',
    kind: 'credit',
    institution_name: null,
    current_balance: '-5.00',
  },
  {
    id: 4,
    name: 'Home Equity Line',
    kind: 'heloc',
    institution_name: null,
    current_balance: '-42500.00',
  },
]

function mountSidebar() {
  return mount(AppSidebar, {
    global: { plugins: [createPinia()], stubs: { RouterLink: RouterLinkStub } },
  })
}

describe('Sidebar', () => {
  it('groups checking/savings and credit accounts by kind', async () => {
    vi.mocked(listAccounts).mockResolvedValue(accounts as never)
    const wrapper = mountSidebar()
    await flushPromises()

    const checkingGroup = wrapper.find('[data-test="group-checking"] ul')
    expect(checkingGroup.findAll('li').length).toBe(2)
    const creditGroup = wrapper.find('[data-test="group-credit"] ul')
    expect(creditGroup.findAll('li').length).toBe(1)
  })

  it('gives a HELOC its own group, out of checking and savings', async () => {
    vi.mocked(listAccounts).mockResolvedValue(accounts as never)
    const wrapper = mountSidebar()
    await flushPromises()

    const helocGroup = wrapper.find('[data-test="group-heloc"] ul')
    expect(helocGroup.findAll('li').length).toBe(1)
    expect(helocGroup.text()).toContain('Home Equity Line')
    // It is neither a bank account nor a card.
    expect(wrapper.find('[data-test="group-checking"] ul').text()).not.toContain(
      'Home Equity Line',
    )
    expect(wrapper.find('[data-test="group-credit"] ul').text()).not.toContain(
      'Home Equity Line',
    )
  })

  it('hides the HELOC group entirely when there is no HELOC', async () => {
    vi.mocked(listAccounts).mockResolvedValue(accounts.slice(0, 3) as never)
    const wrapper = mountSidebar()
    await flushPromises()
    expect(wrapper.find('[data-test="group-heloc"]').exists()).toBe(false)
  })

  it("shows a HELOC's balance owed negatively, like a card", async () => {
    vi.mocked(listAccounts).mockResolvedValue(accounts as never)
    const wrapper = mountSidebar()
    await flushPromises()

    const link = wrapper
      .findAllComponents(RouterLinkStub)
      .find((l) => l.props('to') === '/accounts/4')
    expect(link!.text()).toContain('-$42,500.00')
  })

  it('shows a formatted current-balance hint', async () => {
    vi.mocked(listAccounts).mockResolvedValue(accounts as never)
    const wrapper = mountSidebar()
    await flushPromises()

    const links = wrapper.findAllComponents(RouterLinkStub)
    const checkingLink = links.find((l) => l.props('to') === '/accounts/1')
    expect(checkingLink).toBeTruthy()
    expect(checkingLink!.text()).toContain('$10.00')
  })

  it('exposes nav entries for accounts, bills, budget, import, chat, and settings', () => {
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    const wrapper = mountSidebar()
    expect(wrapper.find('[data-test="nav-accounts"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="nav-bills"]').exists()).toBe(true)
    // Budget is a top-level entry and replaced the Spending by label report (#0308).
    const budget = wrapper
      .findAllComponents(RouterLinkStub)
      .find((link) => link.attributes('data-test') === 'nav-budget')
    expect(budget?.props('to')).toBe('/budget')
    expect(budget?.text()).toBe('Budget')
    expect(wrapper.find('[data-test="nav-spending-by-label"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="nav-import"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="nav-chat"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="nav-settings"]').exists()).toBe(true)
    // Import MS Money moved to the Settings page — no sidebar entry anymore.
    expect(wrapper.find('[data-test="nav-import-money"]').exists()).toBe(false)
  })

  it('renders the mask toggle inside the brand row', () => {
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    const wrapper = mountSidebar()
    const brandRow = wrapper.find('.brand-row')
    expect(brandRow.exists()).toBe(true)
    expect(brandRow.find('[data-test="mask-toggle"]').exists()).toBe(true)
  })

  it('re-renders an already-mounted balance in place when the mask toggles on', async () => {
    vi.mocked(listAccounts).mockResolvedValue(accounts as never)
    const pinia = createPinia()
    setActivePinia(pinia)
    const wrapper = mount(AppSidebar, {
      global: { plugins: [pinia], stubs: { RouterLink: RouterLinkStub } },
    })
    await flushPromises()

    const checkingLink = () =>
      wrapper
        .findAllComponents(RouterLinkStub)
        .find((l) => l.props('to') === '/accounts/1')
    expect(checkingLink()!.text()).toContain('$10.00')

    usePrivacyStore().toggleMask()
    await nextTick()

    expect(checkingLink()!.text()).toContain('$X,XXX.XX')
  })
})

describe('Sidebar (real router)', () => {
  // RouterLinkStub never applies vue-router's active classes, so this exercises
  // the active-link behaviour + lucide SVG rendering with the real router
  // installed (same pattern as App.test.ts).
  it('marks the active nav link and renders lucide SVG icons', async () => {
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/accounts', component: { template: '<div />' } },
        { path: '/chat-history', component: { template: '<div />' } },
        { path: '/bills', component: { template: '<div />' } },
        { path: '/import', component: { template: '<div />' } },
        { path: '/import-money', component: { template: '<div />' } },
        { path: '/settings', component: { template: '<div />' } },
      ],
    })
    await router.push('/accounts')
    await router.isReady()

    const wrapper = mount(AppSidebar, { global: { plugins: [router, createPinia()] } })
    await flushPromises()

    const navAccounts = wrapper.find('[data-test="nav-accounts"]')
    expect(navAccounts.classes()).toContain('router-link-active')
    expect(wrapper.find('nav svg').exists()).toBe(true)

    await router.push('/chat-history')
    await nextTick()
    expect(wrapper.get('[data-test="nav-chat"]').classes()).toContain(
      'router-link-active',
    )
  })
})

describe('Sidebar (chats)', () => {
  it('lists chat sessions and opens them on click (no /chat route)', async () => {
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    vi.mocked(listSessions).mockResolvedValue([
      chatSession(1, 'Rent'),
      chatSession(2, null),
    ] as never)
    const pinia = createPinia()
    const wrapper = mount(AppSidebar, {
      global: { plugins: [pinia], stubs: { RouterLink: RouterLinkStub } },
    })
    await flushPromises()

    const group = wrapper.find('[data-test="group-chats"]')
    expect(group.text()).toContain('Rent')
    expect(group.text()).toContain('Untitled')
    // Session rows are buttons that open the panel at the chosen session —
    // there is no `/chat/:id` RouterLink anymore.
    expect(group.findAllComponents(RouterLinkStub)).toHaveLength(0)
    const row1 = wrapper.find('[data-test="chat-session-1"]')
    expect(row1.exists()).toBe(true)
    await row1.trigger('click')
    await flushPromises()
    const chatStore = useChatStore()
    expect(chatStore.open).toBe(true)
    expect(chatStore.activeSessionId).toBe(1)
  })

  it('links the Chat History nav item to the full-history page', async () => {
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    vi.mocked(listSessions).mockResolvedValue([chatSession(1, 'Rent')] as never)
    const pinia = createPinia()
    const wrapper = mount(AppSidebar, {
      global: { plugins: [pinia], stubs: { RouterLink: RouterLinkStub } },
    })
    await flushPromises()

    const nav = wrapper
      .findAllComponents(RouterLinkStub)
      .find((link) => link.attributes('data-test') === 'nav-chat')
    expect(nav?.text()).toBe('Chat History')
    expect(nav?.props('to')).toBe('/chat-history')
  })

  it('shows only the six most recently updated chats', async () => {
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    vi.mocked(listSessions).mockResolvedValue(
      Array.from({ length: 8 }, (_, index) => ({
        ...chatSession(index + 1, `Chat ${index + 1}`),
        updated_at: `2026-08-${String(index + 1).padStart(2, '0')}T12:00:00Z`,
      })) as never,
    )
    const wrapper = mountSidebar()
    await flushPromises()

    const rows = wrapper.findAll('[data-test^="chat-session-"]')
    expect(rows).toHaveLength(6)
    expect(rows.map((row) => row.text())).toEqual([
      'Chat 8',
      'Chat 7',
      'Chat 6',
      'Chat 5',
      'Chat 4',
      'Chat 3',
    ])
  })

  it('creates a new chat session', async () => {
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    vi.mocked(createSession).mockResolvedValue(chatSession(9, null) as never)
    vi.mocked(listSessions).mockResolvedValue([chatSession(9, null)] as never)
    const wrapper = mountSidebar()
    await flushPromises()

    await wrapper.find('[data-test="new-chat"]').trigger('click')
    await flushPromises()
    expect(createSession).toHaveBeenCalled()
    expect(wrapper.find('[data-test="group-chats"]').text()).toContain('Untitled')
  })

  it('deletes a chat session', async () => {
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    vi.mocked(deleteSession).mockResolvedValue(undefined)
    // The initial load shows the session; the post-delete reload is empty.
    vi.mocked(listSessions)
      .mockResolvedValueOnce([chatSession(1, 'Rent')] as never)
      .mockResolvedValue([])
    const wrapper = mountSidebar()
    await flushPromises()

    await wrapper.find('[data-test="delete-chat-1"]').trigger('click')
    await flushPromises()
    expect(deleteSession).toHaveBeenCalledWith(1)
    expect(wrapper.find('[data-test="group-chats"]').text()).not.toContain('Rent')
  })
})
