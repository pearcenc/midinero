import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import LabelSelect from '@/components/LabelSelect.vue'
import { createLabel, listLabels } from '@/api/recurring'

import type { Label } from '@/api/types'
import { useLabelsStore } from '@/stores/labels'

vi.mock('@/api/recurring', () => ({
  listLabels: vi.fn(),
  createLabel: vi.fn(),
}))

const labels = [
  { id: 1, name: 'Utilities', color: '#2563eb', spending_visible: true },
  { id: 2, name: 'Housing', color: '#7c3aed', spending_visible: true },
]

function mountSelect(selected: Label | null = null) {
  return mount(LabelSelect, {
    props: { modelValue: selected },
    global: { plugins: [createPinia()] },
  })
}

describe('LabelSelect', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetAllMocks()
  })

  it('picks one existing label and emits it', async () => {
    vi.mocked(listLabels).mockResolvedValue(labels as never)
    const wrapper = mountSelect()
    await flushPromises()

    await wrapper.find('[data-test="label-input"]').trigger('focus')
    const options = wrapper.findAll('[data-test="label-option"]')
    expect(options).toHaveLength(2)
    await options[1].trigger('click')

    expect(wrapper.emitted('update:modelValue')![0][0]).toEqual(labels[1])
    expect(wrapper.find('[data-test="label-options"]').exists()).toBe(false)
  })

  it('shows the selected label and lists every option, not just the match', async () => {
    vi.mocked(listLabels).mockResolvedValue(labels as never)
    const wrapper = mountSelect(labels[0])
    await flushPromises()

    const input = wrapper.find('[data-test="label-input"]')
    expect((input.element as HTMLInputElement).value).toBe('Utilities')
    await input.trigger('focus')
    const options = wrapper.findAll('[data-test="label-option"]')
    expect(options).toHaveLength(2)
    expect(options[0].classes()).toContain('selected')
    expect(wrapper.find('[data-test="label-create"]').exists()).toBe(false)
  })

  it('preserves the menu scroll when the shared label list is refreshed', async () => {
    vi.mocked(listLabels).mockResolvedValue(
      labels.map((label) => ({ ...label, usage: 0 })),
    )
    const wrapper = mountSelect()
    await flushPromises()
    await wrapper.get('[data-test="label-input"]').trigger('focus')
    const menu = wrapper.get('[data-test="label-options"]')
    menu.element.scrollTop = 32
    const store = useLabelsStore()
    store.labels = store.labels.map((label) => ({ ...label, usage: 1 }))
    await flushPromises()
    expect(menu.element.scrollTop).toBe(32)
  })

  it('clears the label to none', async () => {
    vi.mocked(listLabels).mockResolvedValue(labels as never)
    const wrapper = mountSelect(labels[0])
    await flushPromises()

    await wrapper.find('[data-test="label-clear"]').trigger('click')

    expect(wrapper.emitted('update:modelValue')![0][0]).toBeNull()
  })

  it('offers no clear button when nothing is selected', async () => {
    vi.mocked(listLabels).mockResolvedValue(labels as never)
    const wrapper = mountSelect()
    await flushPromises()

    expect(wrapper.find('[data-test="label-clear"]').exists()).toBe(false)
  })

  it('restores the selected name when the input loses focus', async () => {
    vi.mocked(listLabels).mockResolvedValue(labels as never)
    const wrapper = mountSelect(labels[0])
    await flushPromises()

    const input = wrapper.find('[data-test="label-input"]')
    await input.setValue('Hou')
    await input.trigger('blur')

    expect((input.element as HTMLInputElement).value).toBe('Utilities')
    expect(wrapper.emitted('update:modelValue')).toBeUndefined()
  })

  it('creates a new label from free text (auto palette color)', async () => {
    vi.mocked(listLabels).mockResolvedValue([] as never)
    // Backend assigns a palette color when none is supplied; the returned label
    // carries it so the inline-created label renders with a color (AC.10).
    vi.mocked(createLabel).mockResolvedValue({
      id: 9,
      name: 'Groceries',
      color: '#059669',
      spending_visible: true,
    } as never)
    const wrapper = mountSelect()
    await flushPromises()

    const input = wrapper.find('[data-test="label-input"]')
    await input.setValue('Groceries')
    await input.trigger('focus')

    const create = wrapper.find('[data-test="label-create"]')
    expect(create.exists()).toBe(true)
    await create.trigger('click')
    await flushPromises()

    expect(wrapper.emitted('update:modelValue')![0][0]).toEqual({
      id: 9,
      name: 'Groceries',
      color: '#059669',
      spending_visible: true,
    })
  })
})
