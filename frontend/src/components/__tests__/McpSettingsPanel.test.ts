import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { getMcpStatus, issueMcpToken } from '@/api/settings'
import McpSettingsPanel from '@/components/McpSettingsPanel.vue'
import { useDataSyncStore } from '@/stores/dataSync'

vi.mock('@/api/settings', () => ({
  getMcpStatus: vi.fn(),
  issueMcpToken: vi.fn(),
}))

const empty = { available: true, configured: false, generation: null }
const first = { ...empty, configured: true, generation: 'first' }
const rotated = { ...first, generation: 'rotated' }
const writeText = vi.fn()

async function panel() {
  const pinia = createPinia()
  const wrapper = mount(McpSettingsPanel, { global: { plugins: [pinia] } })
  await flushPromises()
  return { wrapper, sync: useDataSyncStore(pinia) }
}

describe('MCP Settings', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    vi.mocked(getMcpStatus).mockResolvedValue(empty)
    writeText.mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
  })

  it('hides the controls when MCP is unavailable', async () => {
    vi.mocked(getMcpStatus).mockResolvedValue({
      ...empty,
      available: false,
    })
    const { wrapper } = await panel()
    expect(wrapper.find('[data-test="mcp-settings"]').exists()).toBe(false)
  })

  it('issues once, retains the one-time token through its own revision, then copies and dismisses', async () => {
    const { wrapper, sync } = await panel()
    vi.mocked(getMcpStatus).mockResolvedValue(first)
    vi.mocked(issueMcpToken).mockResolvedValue({ ...first, token: 'synthetic-token' })
    const generate = wrapper.get('button')
    expect(generate.text()).toBe('Generate token')
    await Promise.all([generate.trigger('click'), generate.trigger('click')])
    await flushPromises()
    expect(issueMcpToken).toHaveBeenCalledExactlyOnceWith(null)
    expect(wrapper.get<HTMLInputElement>('input[readonly]').element.value).toBe(
      'synthetic-token',
    )

    sync.receive('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/1/0')
    await flushPromises()
    expect(wrapper.get<HTMLInputElement>('input[readonly]').element.value).toBe(
      'synthetic-token',
    )
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(writeText).toHaveBeenCalledExactlyOnceWith('synthetic-token')
    expect(wrapper.get('[role="status"]').text()).toBe('Token copied')
    await wrapper.findAll('button')[1].trigger('click')
    expect(wrapper.find('input[readonly]').exists()).toBe(false)
    expect(wrapper.get('button').text()).toBe('Regenerate token')
  })

  it('keeps the one-time reveal through status and clipboard failures', async () => {
    const { wrapper, sync } = await panel()
    const token = 'synthetic-token'
    vi.mocked(issueMcpToken).mockResolvedValue({ ...first, token })
    vi.mocked(getMcpStatus).mockRejectedValue(new Error('temporarily offline'))
    await wrapper.get('button').trigger('click')
    await flushPromises()
    const input = wrapper.get<HTMLInputElement>('input[readonly]').element
    expect(input.value).toBe(token)
    expect(wrapper.get('[role="alert"]').text()).toContain('Could not check MCP access')

    sync.receive('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/1/0')
    await flushPromises()
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(writeText).not.toHaveBeenCalled()
    expect(input.value).toBe(token)
    expect(input.selectionEnd).toBe(token.length)

    vi.mocked(getMcpStatus).mockResolvedValue(first)
    writeText.mockRejectedValueOnce(new Error('clipboard unavailable'))
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(input.value).toBe(token)
    expect(wrapper.get('[role="alert"]').text()).toContain(
      'Copy the selected token manually',
    )
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="status"]').text()).toBe('Token copied')
  })

  it('clears a token rotated elsewhere before copying or on a live refresh', async () => {
    vi.mocked(getMcpStatus).mockResolvedValue(first)
    const { wrapper, sync } = await panel()
    vi.mocked(getMcpStatus).mockResolvedValue(rotated)
    vi.mocked(issueMcpToken).mockResolvedValue({
      ...rotated,
      token: 'synthetic-rotation',
    })
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(issueMcpToken).toHaveBeenCalledExactlyOnceWith('first')
    vi.mocked(getMcpStatus).mockResolvedValue(first)
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(writeText).not.toHaveBeenCalled()
    expect(wrapper.find('input[readonly]').exists()).toBe(false)

    vi.mocked(getMcpStatus).mockResolvedValue(rotated)
    await wrapper.get('button').trigger('click')
    await flushPromises()
    vi.mocked(getMcpStatus).mockResolvedValue(first)
    sync.receive('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/2/0')
    await flushPromises()
    expect(wrapper.find('input[readonly]').exists()).toBe(false)
    expect(wrapper.get('[role="alert"]').text()).toContain('MCP access changed')
  })
})
