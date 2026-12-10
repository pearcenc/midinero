import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import LabelPill from '@/components/LabelPill.vue'

function mountPill(name: string, color: string) {
  return mount(LabelPill, { props: { name, color } })
}

describe('LabelPill', () => {
  it('renders the label name with its color as text and border', () => {
    const wrapper = mountPill('utilities', '#2563eb')
    const pill = wrapper.get('.label-pill')

    expect(pill.text()).toBe('utilities')
    // The color is applied to both the text and the 1px outline via inline
    // style (color + border-color); there is no background fill class. jsdom
    // serializes hex colors as rgb(), so assert the rgb equivalent.
    expect(pill.attributes('style')).toContain('border-color: rgb(37, 99, 235)')
    expect(pill.attributes('style')).toContain('color: rgb(37, 99, 235)')
    expect(pill.attributes('style') ?? '').not.toContain('background')
  })

  it('keeps the outline pill classes', () => {
    const pill = mountPill('water', '#7c3aed').get('.label-pill')
    expect(pill.classes()).toContain('label-pill')
  })
})
