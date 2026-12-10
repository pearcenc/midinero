import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import PayeeInput from '@/components/PayeeInput.vue'
import { createPayee, listPayees } from '@/api/recurring'

vi.mock('@/api/recurring', () => ({
  listPayees: vi.fn(),
  createPayee: vi.fn(),
}))

const payees = [
  { id: 1, name: 'Acme Electric' },
  { id: 2, name: 'Mortgage' },
]

function mountInput(modelValue: (typeof payees)[number] | null = null) {
  return mount(PayeeInput, {
    props: { modelValue },
    global: { plugins: [createPinia()] },
  })
}

describe('PayeeInput', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetAllMocks()
  })

  it('lists payees on focus and emits the selected payee', async () => {
    vi.mocked(listPayees).mockResolvedValue(payees as never)
    const wrapper = mountInput()
    await flushPromises()

    const input = wrapper.find('[data-test="payee-input"]')
    await input.trigger('focus')

    const options = wrapper.findAll('[data-test="payee-option"]')
    expect(options).toHaveLength(2)
    await options[0].trigger('mousedown')

    expect(wrapper.emitted('update:modelValue')![0]).toEqual([payees[0]])
  })

  it('displays the selected payee and stays synchronized with model changes', async () => {
    const wrapper = mountInput(payees[0])
    const input = wrapper.find('[data-test="payee-input"]')

    expect((input.element as HTMLInputElement).value).toBe('Acme Electric')

    await wrapper.setProps({ modelValue: payees[1] })
    expect((input.element as HTMLInputElement).value).toBe('Mortgage')

    await wrapper.setProps({ modelValue: null })
    expect((input.element as HTMLInputElement).value).toBe('')
  })

  it('offers a create option and resolves it via the API', async () => {
    vi.mocked(listPayees).mockResolvedValue([] as never)
    vi.mocked(createPayee).mockResolvedValue({ id: 77, name: 'Brand New Co' } as never)
    const wrapper = mountInput()
    await flushPromises()

    const input = wrapper.find('[data-test="payee-input"]')
    await input.setValue('Brand New Co')
    await input.trigger('focus')

    const create = wrapper.find('[data-test="payee-create"]')
    expect(create.exists()).toBe(true)
    await create.trigger('mousedown')
    await flushPromises()

    // ensure() created it; the selected payee is emitted with a stable id.
    const emitted = wrapper.emitted('update:modelValue')![0][0] as { id: number }
    expect(emitted.id).toBe(77)
    expect((input.element as HTMLInputElement).value).toBe('Brand New Co')
  })
})
