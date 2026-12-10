import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'

import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it } from 'vitest'

import TitleBarActions from '@/components/TitleBarActions.vue'
import { useIdentityStore } from '@/stores/identity'

import type { Role } from '@/api/types'

function mountBar(displayName = 'Anon Admin', role: Role = 'Admin') {
  const pinia = createPinia()
  setActivePinia(pinia)
  const identity = useIdentityStore()
  identity.displayName = displayName
  identity.role = role
  return mount(TitleBarActions, { global: { plugins: [pinia] } })
}

describe('TitleBarActions', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('renders the display name immediately left of the chat toggle', () => {
    const wrapper = mountBar('The Boss')
    const order = wrapper.findAll('[data-test]').map((el) => el.attributes('data-test'))
    expect(order).toEqual(['identity-name', 'chat-toggle'])
    expect(wrapper.get('[data-test="identity-name"]').text()).toBe('The Boss')
  })

  it('shows Anon Admin when no identity was asserted', () => {
    const wrapper = mountBar()
    expect(wrapper.get('[data-test="identity-name"]').text()).toBe('Anon Admin')
    expect(wrapper.find('[data-test="read-only-badge"]').exists()).toBe(false)
  })

  it('explains the mode with a badge for a read-only viewer', () => {
    const wrapper = mountBar('Guest Person', 'ReadOnly')
    const order = wrapper.findAll('[data-test]').map((el) => el.attributes('data-test'))
    // The badge precedes the name, which still precedes the toggle.
    expect(order).toEqual(['read-only-badge', 'identity-name', 'chat-toggle'])
    expect(wrapper.get('[data-test="identity-name"]').text()).toBe('Guest Person')
  })

  it('truncates rather than wrapping a long name', () => {
    const wrapper = mountBar('a-very-long-tailnet-login@some-long-domain.example.com')
    const name = wrapper.get('[data-test="identity-name"]')
    // The full value stays available as a tooltip when it is clipped.
    expect(name.attributes('title')).toBe(
      'a-very-long-tailnet-login@some-long-domain.example.com',
    )
    expect(name.classes()).toContain('identity-name')
  })
})

// The identity indicator is required on *every* view, not merely conventional
// there: which mode the app is in must not be legible on some screens and
// mysterious on others (docs/architecture.md § UI foundation, #0192). Asserting
// it over the sources catches the eleventh view, which no per-view test would.
describe('every view composes the title-bar block', () => {
  // Resolves from process.cwd() (the frontend root where vitest runs).
  const viewsDir = join(process.cwd(), 'src/views')
  const views = readdirSync(viewsDir).filter((name) => name.endsWith('.vue'))

  it.each(views)('%s renders <TitleBarActions />', (view) => {
    const source = readFileSync(join(viewsDir, view), 'utf8')
    expect(source).toContain('<TitleBarActions />')
  })
})
