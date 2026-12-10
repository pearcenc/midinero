import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import EditChoiceDialog from '@/components/EditChoiceDialog.vue'

import type { RecurringGridRow } from '@/api/types'

const row = { id: 1, payee: 'Acme Electric', kind: 'bill' } as RecurringGridRow

function mountChooser() {
  return mount(EditChoiceDialog, {
    props: { open: true, row },
    global: { stubs: { teleport: true } },
  })
}

describe('EditChoiceDialog', () => {
  it('offers the series and the individual occurrences', () => {
    const wrapper = mountChooser()
    expect(wrapper.text()).toContain('Edit — Acme Electric')
    expect(wrapper.find('[data-test="edit-series"]').text()).toContain('Edit series')
    expect(wrapper.find('[data-test="edit-occurrences"]').text()).toContain(
      'Edit individual occurrences',
    )
  })

  it('emits the chosen editor', async () => {
    const wrapper = mountChooser()
    await wrapper.find('[data-test="edit-series"]').trigger('click')
    await wrapper.find('[data-test="edit-occurrences"]').trigger('click')
    expect(wrapper.emitted('choose')).toEqual([['series'], ['occurrences']])
  })

  it('closes on Cancel without choosing', async () => {
    const wrapper = mountChooser()
    await wrapper.find('[data-test="edit-choice-cancel"]').trigger('click')
    expect(wrapper.emitted('update:open')).toEqual([[false]])
    expect(wrapper.emitted('choose')).toBeUndefined()
  })
})
