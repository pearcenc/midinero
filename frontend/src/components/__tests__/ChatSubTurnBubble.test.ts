import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import ChatSubTurnBubble from '@/components/ChatSubTurnBubble.vue'
import type { SubTurn } from '@/api/types'

const substurn = (over: Partial<SubTurn> = {}): SubTurn => ({
  id: 's1',
  title: 'Search: used F-150 price',
  summary: null,
  expanded: false,
  ...over,
})

describe('ChatSubTurnBubble', () => {
  it('renders collapsed by default: index + title', () => {
    const wrapper = mount(ChatSubTurnBubble, {
      props: { subturn: substurn(), index: 1 },
    })
    expect(wrapper.find('[data-test="subturn-bubble"]').exists()).toBe(true)
    expect(
      wrapper.get('[data-test="subturn-header"]').attributes('aria-expanded'),
    ).toBe('false')
    expect(wrapper.find('[data-test="subturn-title"]').text()).toContain(
      'Search: used F-150 price',
    )
    // Collapsed: no detail panel visible.
    expect(wrapper.find('[data-test="subturn-detail"]').exists()).toBe(false)
  })

  it('shows the one-line outcome text when collapsed', () => {
    const wrapper = mount(ChatSubTurnBubble, {
      props: {
        subturn: substurn({ summary: 'Write: ledger entry — approved' }),
        index: 2,
      },
    })
    expect(wrapper.find('[data-test="subturn-summary"]').text()).toContain('approved')
  })

  it('clicking emits toggle so the parent can expand it', async () => {
    const wrapper = mount(ChatSubTurnBubble, {
      props: { subturn: substurn(), index: 1 },
    })
    await wrapper.find('[data-test="subturn-header"]').trigger('click')
    expect(wrapper.emitted('toggle')).toHaveLength(1)
  })

  it('reveals full detail when expanded', () => {
    const wrapper = mount(ChatSubTurnBubble, {
      props: {
        subturn: substurn({
          expanded: true,
          title: 'Search: used F-150 price',
          summary: 'Read: forecast — 3 row(s)',
        }),
        index: 1,
      },
    })
    expect(
      wrapper.get('[data-test="subturn-header"]').attributes('aria-expanded'),
    ).toBe('true')
    const detail = wrapper.find('[data-test="subturn-detail"]')
    expect(detail.exists()).toBe(true)
    expect(wrapper.get('[data-test="subturn-header"]').text()).toContain(
      'Search: used F-150 price',
    )
    expect(detail.text()).toContain('Outcome:')
    expect(detail.text()).toContain('forecast')
    expect(
      wrapper.get('[data-test="subturn-bubble"]').element.contains(detail.element),
    ).toBe(true)
  })

  it('contains long expanded header text within the bubble', () => {
    const wrapper = mount(ChatSubTurnBubble, {
      props: {
        subturn: substurn({
          expanded: true,
          title: 'A very long working-bubble title that must remain bounded',
          summary:
            'AnUnbrokenOutcomeValueThatPreviouslySpilledPastTheRightEdgeOfTheExpandedBubble',
        }),
        index: 1,
      },
    })
    expect(wrapper.get('[data-test="subturn-bubble"]').classes()).toContain(
      'subturn-bubble--expanded',
    )
    expect(wrapper.find('[data-test="subturn-summary"]').exists()).toBe(false)
    expect(wrapper.get('[data-test="subturn-detail"]').text()).toContain(
      'AnUnbrokenOutcomeValue',
    )
  })

  it('shows the intermediate model text instead of the outcome when expanded', () => {
    const wrapper = mount(ChatSubTurnBubble, {
      props: {
        subturn: substurn({
          expanded: true,
          text: 'Example Savings — budgeting tool for US households',
        }),
        index: 1,
      },
    })
    const live = wrapper.get('[data-test="subturn-live-text"]')
    expect(live.text()).toContain('budgeting tool')
  })

  it('shows tool arguments when expanded', () => {
    const wrapper = mount(ChatSubTurnBubble, {
      props: {
        subturn: substurn({
          expanded: true,
          title: 'Read: query_financial_data',
          summary: 'Completed',
          args: { account_id: 7, date_from: '2026-07-01' },
        }),
        index: 1,
      },
    })
    const args = wrapper.get('[data-test="subturn-arguments"]').text()
    expect(args).toContain('"account_id": 7')
    expect(args).toContain('"date_from": "2026-07-01"')
  })

  it('hides the empty argument object for no-argument tools', () => {
    const wrapper = mount(ChatSubTurnBubble, {
      props: {
        subturn: substurn({
          expanded: true,
          title: 'Read: list_accounts',
          summary: 'Completed',
          args: {},
        }),
        index: 1,
      },
    })

    expect(wrapper.find('[data-test="subturn-arguments"]').exists()).toBe(false)
  })
})
