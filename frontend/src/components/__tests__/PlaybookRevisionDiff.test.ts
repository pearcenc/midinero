import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'

import type { PlaybookBody } from '@/api/playbooks'
import PlaybookRevisionDiff from '@/components/PlaybookRevisionDiff.vue'

it('shows when an account reference at the same ID changes targets', async () => {
  const before: PlaybookBody = {
    title: 'Monthly reconciliation',
    aliases: [],
    scope: 'Reconcile the account',
    procedure: ['Read the ledger'],
    success_checks: ['Compare balances'],
    pause_conditions: ['Pause for missing data'],
    references: [{ kind: 'account', account_id: 12, generation: 'a'.repeat(64) }],
  }
  const after: PlaybookBody = {
    ...before,
    references: [{ kind: 'account', account_id: 12, generation: 'b'.repeat(64) }],
  }
  const wrapper = mount(PlaybookRevisionDiff, { props: { before, after } })
  expect(wrapper.get('dt').text()).toBe('References')
  expect(wrapper.text()).toContain(
    'The reference now points to a replacement account with ID 12.',
  )
  expect(wrapper.text()).not.toContain('No content changes.')

  await wrapper.setProps({ after: before })
  expect(wrapper.text()).toBe('No content changes.')
})
