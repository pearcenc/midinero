import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import ModelSourcesPanel from '@/components/ModelSourcesPanel.vue'
import {
  createModelEndpoint,
  deleteModelEndpoint,
  deleteModelToken,
  getModelSources,
  replaceModelToken,
  selectModelSource,
  updateModelEndpoint,
} from '@/api/settings'
import type { ModelSources } from '@/api/types'

vi.mock('@/api/settings', () => ({
  getModelSources: vi.fn(),
  createModelEndpoint: vi.fn(),
  updateModelEndpoint: vi.fn(),
  deleteModelEndpoint: vi.fn(),
  selectModelSource: vi.fn(),
  replaceModelToken: vi.fn(),
  deleteModelToken: vi.fn(),
}))

const endpoint = {
  id: 'a'.repeat(32),
  name: 'Example',
  base_url: 'https://provider.example.test/v1',
  wire_api: 'chat' as const,
  models: { chat: 'example-chat' },
  efforts: {},
  token_configured: false,
}

const sources: ModelSources = { active_source: endpoint.id, endpoints: [endpoint] }

async function mounted() {
  const wrapper = mount(ModelSourcesPanel, {
    props: {
      catalog: null,
      sources: structuredClone(sources),
      onSourcesChanged: async (updated: ModelSources) => {
        await wrapper.setProps({ sources: updated })
      },
    },
  })
  await flushPromises()
  return wrapper
}

describe('ModelSourcesPanel', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    vi.mocked(getModelSources).mockResolvedValue(structuredClone(sources))
  })

  it('shows the active destination and a missing token after switching', async () => {
    vi.mocked(selectModelSource).mockResolvedValue({
      ...sources,
      active_source: endpoint.id,
    })
    const wrapper = await mounted()
    expect(wrapper.get('[data-test="active-model-source"]').text()).toContain(
      endpoint.base_url,
    )
    await wrapper.get('[data-test="model-source-select"]').setValue(endpoint.id)
    await flushPromises()
    expect(selectModelSource).toHaveBeenCalledWith(endpoint.id)
    expect(wrapper.get('[data-test="active-model-source"]').text()).toContain(
      endpoint.base_url,
    )
    expect(wrapper.find('[data-test="source-missing-token"]').exists()).toBe(true)
    expect(wrapper.emitted('sources-changed')?.at(-1)).toEqual([
      expect.objectContaining({ active_source: endpoint.id }),
    ])
  })

  it('keeps the token input blank after load and replacement', async () => {
    vi.mocked(getModelSources)
      .mockResolvedValueOnce(structuredClone(sources))
      .mockResolvedValueOnce({
        ...sources,
        endpoints: [{ ...endpoint, token_configured: true }],
      })
    vi.mocked(replaceModelToken).mockResolvedValue({ token_configured: true })
    const wrapper = await mounted()
    await wrapper.get('[data-test="endpoint-edit-select"]').setValue(endpoint.id)
    const input = wrapper.get('[data-test="endpoint-token"]')
    expect((input.element as HTMLInputElement).value).toBe('')
    await input.setValue('synthetic-token')
    await wrapper.get('[data-test="replace-endpoint-token"]').trigger('click')
    await flushPromises()
    expect(replaceModelToken).toHaveBeenCalledWith(endpoint.id, 'synthetic-token')
    expect((input.element as HTMLInputElement).value).toBe('')
    expect(wrapper.get('[data-test="endpoint-token-status"]').text()).toContain(
      'configured',
    )
    expect(wrapper.html()).not.toContain('synthetic-token')
  })

  it('saves per-source models and offers manual entry when catalog fails', async () => {
    vi.mocked(updateModelEndpoint).mockResolvedValue(structuredClone(sources))
    const wrapper = await mounted()
    expect(wrapper.get('[data-test="endpoint-catalog-fallback"]').text()).toContain(
      'manually',
    )
    await wrapper.get('[data-test="endpoint-edit-select"]').setValue(endpoint.id)
    await wrapper.get('[data-test="endpoint-model-chat"]').setValue('new-model')
    await wrapper.get('[data-test="save-endpoint"]').trigger('click')
    await flushPromises()
    expect(updateModelEndpoint).toHaveBeenCalledWith(
      endpoint.id,
      expect.objectContaining({
        models: expect.objectContaining({ chat: 'new-model' }),
      }),
    )
  })

  it('creates and removes endpoints and clears tokens separately', async () => {
    vi.mocked(createModelEndpoint).mockResolvedValue({ id: endpoint.id })
    vi.mocked(selectModelSource).mockResolvedValue({
      ...sources,
      active_source: endpoint.id,
    })
    vi.mocked(deleteModelToken).mockResolvedValue({ token_configured: false })
    vi.mocked(deleteModelEndpoint).mockResolvedValue({
      active_source: 'codex',
      endpoints: [],
    })
    const wrapper = await mounted()
    await wrapper.get('[data-test="endpoint-edit-select"]').setValue('')
    await wrapper.get('[data-test="endpoint-name"]').setValue('Example')
    await wrapper.get('[data-test="endpoint-url"]').setValue(endpoint.base_url)
    await wrapper.get('[data-test="save-endpoint"]').trigger('click')
    await flushPromises()
    expect(createModelEndpoint).toHaveBeenCalled()
    await wrapper.get('[data-test="endpoint-edit-select"]').setValue(endpoint.id)
    await wrapper.get('[data-test="delete-endpoint"]').trigger('click')
    await flushPromises()
    expect(deleteModelEndpoint).toHaveBeenCalledWith(endpoint.id)
  })
})
