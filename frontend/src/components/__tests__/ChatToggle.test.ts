import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { describe, expect, it } from 'vitest'

import ChatToggle from '@/components/ChatToggle.vue'
import { useChatStore } from '@/stores/chat'

describe('ChatToggle', () => {
  it('toggles the chat panel open/closed and tracks aria-pressed', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const chatStore = useChatStore()
    const wrapper = mount(ChatToggle, { global: { plugins: [pinia] } })

    const button = wrapper.find('[data-test="chat-toggle"]')
    expect(button.exists()).toBe(true)
    expect(chatStore.open).toBe(false)
    expect(button.attributes('aria-pressed')).toBe('false')

    await button.trigger('click')
    expect(chatStore.open).toBe(true)
    expect(button.attributes('aria-pressed')).toBe('true')
    expect(button.classes()).toContain('active')

    await button.trigger('click')
    expect(chatStore.open).toBe(false)
    expect(button.attributes('aria-pressed')).toBe('false')
  })
})
