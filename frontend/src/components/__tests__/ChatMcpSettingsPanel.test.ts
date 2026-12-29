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

it('saves selected tools and reviewed handoff for a non-browser service', async () => {
  vi.mocked(listChatMcpServices).mockResolvedValue([])
  vi.mocked(discoverChatMcpTools).mockResolvedValue(['export_report', 'list_reports'])
  const service = {
    name: 'Laptop',
    url: 'https://laptop.example/mcp',
    transport: 'streamable_http' as const,
    tools: ['export_report'],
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
  await wrapper.get('input[value="export_report"]').setValue(true)
  const checkbox = (label: string) =>
    wrapper
      .findAll('label')
      .find((entry) => entry.text() === label)!
      .get('input[type="checkbox"]')
  await checkbox(
    'Allow files from this service to be attached after approval',
  ).setValue(true)
  await checkbox('Enabled in chat').setValue(true)
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(saveChatMcpService).toHaveBeenCalledWith(
    { ...service, attach_resources: true },
    undefined,
  )
  expect(wrapper.get('li').text()).toContain('Laptop · Enabled')
})
