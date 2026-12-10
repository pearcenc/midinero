import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { describe, expect, it, vi } from 'vitest'

import { getApplicationSettings, updateApplicationSettings } from '@/api/settings'

vi.mock('@/api/settings', () => ({
  updateApplicationSettings: vi.fn(),
  getApplicationSettings: vi.fn(),
}))

import MaskToggle from '@/components/MaskToggle.vue'
import { usePrivacyStore } from '@/stores/privacy'

describe('MaskToggle', () => {
  it('renders a button with data-test="mask-toggle"', () => {
    const wrapper = mount(MaskToggle, { global: { plugins: [createPinia()] } })
    expect(wrapper.find('[data-test="mask-toggle"]').exists()).toBe(true)
  })

  it('toggles mask state, aria-pressed, label/title, and active class', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = usePrivacyStore()
    const wrapper = mount(MaskToggle, { global: { plugins: [pinia] } })
    const button = wrapper.find('[data-test="mask-toggle"]')

    expect(store.maskEnabled).toBe(false)
    expect(button.attributes('aria-pressed')).toBe('false')
    expect(button.attributes('aria-label')).toBe('Hide amounts')
    expect(button.attributes('title')).toBe('Hide amounts')
    expect(button.classes()).not.toContain('active')

    await button.trigger('click')

    expect(store.maskEnabled).toBe(true)
    expect(button.attributes('aria-pressed')).toBe('true')
    expect(button.attributes('aria-label')).toBe('Show amounts')
    expect(button.attributes('title')).toBe('Show amounts')
    expect(button.classes()).toContain('active')

    await button.trigger('click')
    expect(store.maskEnabled).toBe(false)
    expect(button.attributes('aria-pressed')).toBe('false')
    expect(updateApplicationSettings).not.toHaveBeenCalled()
    expect(getApplicationSettings).not.toHaveBeenCalled()
  })
})
