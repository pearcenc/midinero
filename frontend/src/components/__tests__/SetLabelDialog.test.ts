import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import SetLabelDialog from '@/components/SetLabelDialog.vue'
import { createLabel, listLabels } from '@/api/recurring'
import { useLabelsStore } from '@/stores/labels'

vi.mock('@/api/recurring', () => ({
  listLabels: vi.fn(),
  createLabel: vi.fn(),
}))

function mountDialog(current: number | null | undefined, loading = false) {
  const pinia = createPinia()
  setActivePinia(pinia)
  useLabelsStore().labels = [
    { id: 1, name: 'Dining', color: '#2563eb', spending_visible: true, usage: 3 },
    { id: 2, name: 'Travel', color: '#7c3aed', spending_visible: true, usage: 1 },
  ]
  return mount(SetLabelDialog, {
    props: { count: 2, current, loading },
    global: { plugins: [pinia] },
  })
}

const confirmDisabled = (wrapper: ReturnType<typeof mountDialog>) =>
  wrapper.get('[data-test="confirm-label"]').attributes('disabled') !== undefined

describe('SetLabelDialog', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetAllMocks()
  })

  it('pre-selects nothing for a mixed selection and waits for a choice', async () => {
    const wrapper = mountDialog(undefined)

    expect(wrapper.find('[data-test="label-modal-mixed"]').exists()).toBe(true)
    expect(wrapper.findAll('input:checked')).toHaveLength(0)
    expect(confirmDisabled(wrapper)).toBe(true)

    await wrapper.get('[data-test="label-choice-2"] input').setValue(true)
    expect(confirmDisabled(wrapper)).toBe(false)
    await wrapper.get('[data-test="confirm-label"]').trigger('click')
    expect(wrapper.emitted('confirm')).toEqual([[2]])
  })

  it('pre-selects the shared label and only confirms a change', async () => {
    const wrapper = mountDialog(1)

    expect(wrapper.find('[data-test="label-modal-mixed"]').exists()).toBe(false)
    expect(wrapper.get('[data-test="label-choice-1"] input').element).toHaveProperty(
      'checked',
      true,
    )
    expect(confirmDisabled(wrapper)).toBe(true)

    await wrapper.get('[data-test="label-choice-none"] input').setValue(true)
    await wrapper.get('[data-test="confirm-label"]').trigger('click')
    expect(wrapper.emitted('confirm')).toEqual([[null]])
  })

  it('follows a current label that arrives after opening', async () => {
    const wrapper = mountDialog(undefined, true)
    expect(wrapper.find('[data-test="label-modal-loading"]').exists()).toBe(true)
    expect(confirmDisabled(wrapper)).toBe(true)

    await wrapper.setProps({ current: null, loading: false })
    expect(wrapper.get('[data-test="label-choice-none"] input').element).toHaveProperty(
      'checked',
      true,
    )
  })

  it('emits cancel', async () => {
    const wrapper = mountDialog(null)
    await wrapper.get('[data-test="cancel-label"]').trigger('click')
    expect(wrapper.emitted('cancel')).toHaveLength(1)
  })

  it('creates a new label and selects it for confirm', async () => {
    const pets = { id: 9, name: 'Pets', color: '#445566', spending_visible: true }
    vi.mocked(createLabel).mockResolvedValue(pets)
    vi.mocked(listLabels).mockResolvedValue([
      { id: 1, name: 'Dining', color: '#2563eb', spending_visible: true, usage: 3 },
      { id: 2, name: 'Travel', color: '#7c3aed', spending_visible: true, usage: 1 },
      { ...pets, usage: 0 },
    ])
    const wrapper = mountDialog(null)

    expect(
      wrapper.get('[data-test="label-create-add"]').attributes('disabled'),
    ).toBeDefined()
    await wrapper.get('[data-test="label-create-name"]').setValue('  Pets ')
    await wrapper.get('[data-test="label-create-form"]').trigger('submit')
    await flushPromises()

    expect(createLabel).toHaveBeenCalledWith('Pets', undefined)
    expect(wrapper.get('[data-test="label-choice-9"] input').element).toHaveProperty(
      'checked',
      true,
    )
    expect(
      (wrapper.get('[data-test="label-create-name"]').element as HTMLInputElement)
        .value,
    ).toBe('')
    await wrapper.get('[data-test="confirm-label"]').trigger('click')
    expect(wrapper.emitted('confirm')).toEqual([[9]])
  })

  it('selects an existing label instead of creating a duplicate', async () => {
    const wrapper = mountDialog(null)
    await wrapper.get('[data-test="label-create-name"]').setValue('travel')
    await wrapper.get('[data-test="label-create-form"]').trigger('submit')
    await flushPromises()

    expect(createLabel).not.toHaveBeenCalled()
    expect(wrapper.get('[data-test="label-choice-2"] input').element).toHaveProperty(
      'checked',
      true,
    )
  })

  it('shows an error when creating fails', async () => {
    vi.mocked(createLabel).mockRejectedValue(new Error('Label name taken'))
    const wrapper = mountDialog(null)
    await wrapper.get('[data-test="label-create-name"]').setValue('Pets')
    await wrapper.get('[data-test="label-create-form"]').trigger('submit')
    await flushPromises()

    expect(wrapper.get('[data-test="label-create-error"]').text()).toBe(
      'Label name taken',
    )
    expect(wrapper.emitted('confirm')).toBeUndefined()
  })
})
