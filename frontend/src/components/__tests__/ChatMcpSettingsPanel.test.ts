import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'

import {
  discoverChatMcpTools,
  listChatMcpServices,
  saveChatMcpService,
} from '@/api/settings'
import ChatMcpSettingsPanel from '@/components/ChatMcpSettingsPanel.vue'

vi.mock('@/api/settings', () => ({
  deleteChatMcpService: vi.fn(),
  discoverChatMcpTools: vi.fn(),
  listChatMcpServices: vi.fn(),
  saveChatMcpService: vi.fn(),
}))

it('discovers tools and saves only the selected ones', async () => {
  vi.mocked(listChatMcpServices).mockResolvedValue([])
  vi.mocked(discoverChatMcpTools).mockResolvedValue([
    'browser_snapshot',
    'browser_close',
  ])
  const service = {
    name: 'Laptop',
    url: 'https://laptop.example/mcp',
    transport: 'streamable_http' as const,
    tools: ['browser_snapshot'],
    enabled: true,
  }
  vi.mocked(saveChatMcpService).mockResolvedValue({ ...service, id: 'abcdef123456' })
  const wrapper = mount(ChatMcpSettingsPanel)
  await flushPromises()
  await wrapper.get('button').trigger('click')
  await wrapper.get('input[maxlength="80"]').setValue(service.name)
  await wrapper.get('input[type="url"]').setValue(service.url)
  await wrapper.get('form button[type="button"]').trigger('click')
  await flushPromises()
  expect(discoverChatMcpTools).toHaveBeenCalledWith({
    ...service,
    tools: [],
    enabled: false,
  })
  await wrapper.get('input[value="browser_snapshot"]').setValue(true)
  await wrapper.get('input[type="checkbox"]:not([value])').setValue(true)
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(saveChatMcpService).toHaveBeenCalledWith(service, undefined)
  expect(wrapper.get('li').text()).toContain('Laptop · Enabled')
})
