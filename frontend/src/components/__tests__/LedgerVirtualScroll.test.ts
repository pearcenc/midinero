import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import LedgerVirtualScroll from '@/components/LedgerVirtualScroll.vue'
import type { LedgerEntry } from '@/api/types'

function makeEntry(i: number): LedgerEntry {
  return {
    id: i,
    date: `2026-01-${String((i % 28) + 1).padStart(2, '0')}`,
    amount: `${i}.00`,
    payee: `Payee ${i}`,
    memo: null,
    check_num: null,
    source: 'manual',
    status: 'manual',
    match_state: 'no_match',
    running_balance: `${i * 10}.00`,
  }
}

function defineClientHeight(el: HTMLElement, value: number) {
  Object.defineProperty(el, 'clientHeight', { configurable: true, value })
}

function defineScrollTop(el: HTMLElement, value: number) {
  Object.defineProperty(el, 'scrollTop', {
    configurable: true,
    get: () => (el as { __st?: number }).__st ?? 0,
    set: (v: number) => {
      ;(el as { __st?: number }).__st = v
    },
  })
  ;(el as { __st?: number }).__st = value
}

function defineScrollHeight(el: HTMLElement, value: number) {
  Object.defineProperty(el, 'scrollHeight', { configurable: true, value })
}

describe('LedgerVirtualScroll', () => {
  it('renders only a window + overscan, not the full list', () => {
    const entries = Array.from({ length: 50 }, (_, i) => makeEntry(i + 1))
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries, loading: false },
      attachTo: document.body,
    })
    const el = wrapper.find('[data-test="lv-container"]').element as HTMLElement
    defineClientHeight(el, 360) // 10 visible rows at 36px
    defineScrollTop(el, 0)
    defineScrollHeight(el, 50 * 36)
    el.dispatchEvent(new Event('scroll'))

    const rows = wrapper.findAll('.lv-row')
    expect(rows.length).toBeGreaterThan(0)
    expect(rows.length).toBeLessThan(50) // virtualized, not all 50 rendered
  })

  it('emits load-previous when scrolled near the top (older rows)', () => {
    const entries = Array.from({ length: 50 }, (_, i) => makeEntry(i + 1))
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries, loading: false },
      attachTo: document.body,
    })
    const el = wrapper.find('[data-test="lv-container"]').element as HTMLElement
    defineClientHeight(el, 360)
    defineScrollHeight(el, 50 * 36)
    defineScrollTop(el, 10) // near the top edge
    el.dispatchEvent(new Event('scroll'))

    expect(wrapper.emitted('load-previous')).toBeTruthy()
  })

  it('jumps to the bottom when scrollKey increments (default = newest)', async () => {
    const entries = Array.from({ length: 200 }, (_, i) => makeEntry(i + 1))
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries, loading: false, scrollKey: 0 },
      attachTo: document.body,
    })
    const el = wrapper.find('[data-test="lv-container"]').element as HTMLElement
    defineClientHeight(el, 360)
    defineScrollTop(el, 0)
    defineScrollHeight(el, 200 * 36)

    // Trigger the parent's "land at the newest entries" signal.
    await wrapper.setProps({ scrollKey: 1 })
    await flushPromises()

    // The container should now be scrolled to the very bottom.
    expect((el as { __st?: number }).__st).toBe(200 * 36)
  })

  it('opens scrolled to the bottom (newest entries) on mount', async () => {
    const entries = Array.from({ length: 200 }, (_, i) => makeEntry(i + 1))
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries, loading: false },
      attachTo: document.body,
    })
    const el = wrapper.find('[data-test="lv-container"]').element as HTMLElement
    // Size the container *before* the mount-time bottom-snap resolves so the
    // snap has a real height to work with — mirroring the layout race in the
    // browser, where the height is already final by the time the snap runs.
    defineClientHeight(el, 360)
    defineScrollTop(el, 0)
    defineScrollHeight(el, 200 * 36)
    await flushPromises()

    // Mount alone (no scrollKey bump) must leave the view at the true bottom.
    expect((el as { __st?: number }).__st).toBe(200 * 36)
  })

  it('keeps ascending order and shows the newest rows at the bottom', async () => {
    const entries = Array.from({ length: 200 }, (_, i) => makeEntry(i + 1))
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries, loading: false, scrollKey: 0 },
      attachTo: document.body,
    })
    const el = wrapper.find('[data-test="lv-container"]').element as HTMLElement
    defineClientHeight(el, 360)
    defineScrollTop(el, 0)
    defineScrollHeight(el, 200 * 36)

    await wrapper.setProps({ scrollKey: 1 })
    await flushPromises()

    // Pinned to the true bottom.
    expect((el as { __st?: number }).__st).toBe(200 * 36)

    // The virtualized window now renders the newest entries, in ascending order.
    const visibleIds = wrapper
      .findAll('.lv-row')
      .map((row) => Number(row.attributes('data-test')?.replace('lv-row-', '')))
    expect(visibleIds.length).toBeGreaterThan(0)
    expect(Math.max(...visibleIds)).toBe(200)
    expect(visibleIds).toEqual([...visibleIds].sort((a, b) => a - b))
  })

  it('emits select with the clicked row', () => {
    const entries = [makeEntry(3)]
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries, loading: false },
      attachTo: document.body,
    })
    const el = wrapper.find('[data-test="lv-container"]').element as HTMLElement
    defineClientHeight(el, 360)
    defineScrollTop(el, 0)
    defineScrollHeight(el, entries.length * 36)
    el.dispatchEvent(new Event('scroll'))

    wrapper.find('[data-test="lv-row-3"]').trigger('click')
    expect(wrapper.emitted('select')?.[0]?.[0]).toMatchObject({ id: 3 })
  })

  it('renders an edited-source warning marker with a tooltip title', () => {
    const edited: LedgerEntry = {
      ...makeEntry(1),
      status: 'imported_edited',
      source: 'imported',
      original_amount: '-5.00',
      original_date: '2026-01-01',
      original_payee: 'Original',
    }
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [edited], loading: false },
      attachTo: document.body,
    })
    const el = wrapper.find('[data-test="lv-container"]').element as HTMLElement
    defineClientHeight(el, 360)
    defineScrollTop(el, 0)
    defineScrollHeight(el, 36)
    el.dispatchEvent(new Event('scroll'))

    const source = wrapper.find('.source.edited')
    expect(source.exists()).toBe(true)
    expect(source.attributes('title')).toContain('original')
  })

  it('shares the same auto-sized column track list between header and rows', () => {
    const entries = Array.from({ length: 50 }, (_, i) => makeEntry(i + 1))
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries, loading: false },
      attachTo: document.body,
    })
    const el = wrapper.find('[data-test="lv-container"]').element as HTMLElement
    defineClientHeight(el, 360)
    defineScrollTop(el, 0)
    defineScrollHeight(el, 50 * 36)
    el.dispatchEvent(new Event('scroll'))

    const header = wrapper.find('[data-test="lv-header"]').element as HTMLElement
    const row = wrapper.find('.lv-row').element as HTMLElement
    // The sticky header and each row share one track list (fr + fixed px) so the
    // columns line up. Content-based tracks (max-content/auto) would misalign
    // header vs row because they are separate grid containers.
    const expected =
      '24px minmax(84px, 1fr) minmax(90px, 1fr) minmax(160px, 1fr) 52px 100px minmax(170px, 1fr) 120px 36px'
    expect(header.style.gridTemplateColumns).toBe(expected)
    expect(row.style.gridTemplateColumns).toBe(expected)
  })

  it('places Label as the second column and renders one label pill with its color', () => {
    const labelled: LedgerEntry = {
      ...makeEntry(1),
      label: { id: 10, name: 'utilities', color: '#2563eb', spending_visible: true },
    }
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [labelled, makeEntry(2)], loading: false },
      attachTo: document.body,
    })
    const el = wrapper.find('[data-test="lv-container"]').element as HTMLElement
    defineClientHeight(el, 360)
    defineScrollHeight(el, 72)
    el.dispatchEvent(new Event('scroll'))

    // Header order: Date, Label, Payee / Memo, ...
    const headerLabels = wrapper
      .find('[data-test="lv-header"]')
      .findAll('span')
      .map((s) => s.text().trim())
    expect(headerLabels.slice(0, 4)).toEqual(['', 'Date', 'Label', 'Payee / Memo'])

    const pills = wrapper.find('[data-test="lv-row-1"]').findAll('.label-pill')
    expect(pills).toHaveLength(1)
    expect(pills[0].text()).toBe('utilities')
    // jsdom serializes hex colors as rgb(); #2563eb -> rgb(37,99,235) on the
    // inline style (text + border).
    expect(pills[0].attributes('style')).toContain('rgb(37, 99, 235)')
    // An unlabelled entry renders an empty Label cell.
    expect(wrapper.find('[data-test="lv-row-2"]').findAll('.label-pill')).toHaveLength(
      0,
    )
  })

  it('offers row checkboxes without a select-all control and edits from the footer', async () => {
    const entries = [makeEntry(3)]
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries, loading: false, selectedIds: [] },
      attachTo: document.body,
    })
    const el = wrapper.find('[data-test="lv-container"]').element as HTMLElement
    defineClientHeight(el, 360)
    defineScrollHeight(el, 36)
    el.dispatchEvent(new Event('scroll'))

    expect(wrapper.find('[data-test="lv-header"] input').exists()).toBe(false)
    await wrapper.get('[data-test="select-entry-3"]').setValue(true)
    expect(wrapper.emitted('toggle-selection')?.[0]).toEqual([3])

    await wrapper.setProps({ selectedIds: [3] })
    await wrapper.get('[data-test="set-label"]').trigger('click')
    expect(wrapper.emitted('set-label')).toBeTruthy()
  })

  it('applies zebra striping by absolute index regardless of scroll window', () => {
    const entries = Array.from({ length: 50 }, (_, i) => makeEntry(i + 1))
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries, loading: false },
      attachTo: document.body,
    })
    const el = wrapper.find('[data-test="lv-container"]').element as HTMLElement
    defineClientHeight(el, 360)
    // floor(324 / 36) = 9; startIndex = 9 - OVERSCAN(6) = 3 -> an ODD window
    // start, so parity must be computed from the absolute index, not render
    // order.
    defineScrollTop(el, 324)
    defineScrollHeight(el, 50 * 36)
    el.dispatchEvent(new Event('scroll'))

    const rows = wrapper.findAll('.lv-row')
    expect(rows.length).toBeGreaterThan(0)
    for (const row of rows) {
      const id = Number(row.attributes('data-test')?.replace('lv-row-', ''))
      // entry.id is 1-based, so absolute index = id - 1. Even absolute
      // indices carry lv-row--alt.
      const absoluteIndex = id - 1
      expect(row.classes().includes('lv-row--alt')).toBe(absoluteIndex % 2 === 0)
    }
  })

  it('keeps the visual position when older rows are prepended above the window', async () => {
    // Current loaded window: ids 11..15 (5 rows).
    const initial = Array.from({ length: 5 }, (_, i) => makeEntry(i + 11))
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: initial, loading: false },
      attachTo: document.body,
    })
    const el = wrapper.find('[data-test="lv-container"]').element as HTMLElement
    defineClientHeight(el, 360)
    defineScrollHeight(el, 500)
    await flushPromises() // let the mount bottom-snap settle (snaps to scrollHeight)
    // Mock the user as scrolled partway down the loaded rows; this overrides
    // the mount snap's position so the prepend adjustment is unambiguous.
    defineScrollTop(el, 150)
    // (The mount snap leaves a pending rAF/setTimeout that checks "still at
    // bottom?" — it will not re-snap since 150+360 >= 500-1, and it never fires
    // within this synchronous test anyway.)

    // Prepending 10 older rows (ids 1..10) pushes everything down by
    // 10 * ROW_H = 360px. The view must mirror that shift so the same rows
    // stay in view — the 10 older rows appear above, as if always hidden there.
    const prepended = Array.from({ length: 15 }, (_, i) => makeEntry(i + 1))
    await wrapper.setProps({ entries: prepended })
    await flushPromises()

    expect((el as { __st?: number }).__st).toBe(150 + 10 * 36)
  })

  it('establishes the prepend anchor after a data load, not only at mount', async () => {
    // Mirrors the real app (issue: the old watcher only anchored at mount when
    // entries are empty, so the anchor was never set after the first load and
    // the first prepend never compensated — the view jumped). Mount with no
    // entries, then populate (parent's loadTail), then prepend.
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [], loading: false },
      attachTo: document.body,
    })
    const el = wrapper.find('[data-test="lv-container"]').element as HTMLElement
    defineClientHeight(el, 360)
    defineScrollHeight(el, 500)
    defineScrollTop(el, 0)
    await flushPromises()

    // First population (loadTail): ids 11..15. Establishes the anchor.
    const firstLoad = Array.from({ length: 5 }, (_, i) => makeEntry(i + 11))
    await wrapper.setProps({ entries: firstLoad })
    await flushPromises()
    defineScrollTop(el, 80) // user has scrolled partway down

    // A genuine prepend of 10 older rows must raise scrollTop by 10 * ROW_H so
    // the same rows stay in view — proving the anchor survived the first load.
    const prepended = Array.from({ length: 15 }, (_, i) => makeEntry(i + 1))
    await wrapper.setProps({ entries: prepended })
    await flushPromises()

    expect((el as { __st?: number }).__st).toBe(80 + 10 * 36)
  })
})

// ---- Phase 6: reconciliation super rows -------------------------------------

function makeProposed(i: number): LedgerEntry {
  return {
    ...makeEntry(i),
    source: 'imported',
    status: 'imported',
    match_state: 'can_match',
    amount: '-30.00',
    reconciliation: {
      link_id: 100,
      status: 'proposed',
      source: 'auto',
      occurrence_id: 9,
      due_date: '2026-08-15',
      scheduled_amount: '30.00',
      item_id: i + 50,
      series_payee: 'Rent Co',
      kind: 'bill',
    },
  }
}

function scrollToTop(wrapper: ReturnType<typeof mount>) {
  const el = wrapper.find('[data-test="lv-container"]').element as HTMLElement
  defineClientHeight(el, 360)
  defineScrollTop(el, 0)
  defineScrollHeight(el, 2000)
  el.dispatchEvent(new Event('scroll'))
}

describe('reconciliation super row', () => {
  it('renders a single super row (no generic base row) for a proposed link', () => {
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [makeProposed(1)], loading: false },
      attachTo: document.body,
    })
    scrollToTop(wrapper)

    // Issue #0025: a proposed entry renders ONLY the super row — the generic
    // `lv-row-<id>` base transaction row is no longer drawn beneath it.
    const superRow = wrapper.find('[data-test="super-row-1"]')
    expect(superRow.exists()).toBe(true)
    expect(wrapper.find('[data-test="lv-row-1"]').exists()).toBe(false)
    // Bank side: the entry's own payee/amount/date.
    expect(superRow.text()).toContain('Bank')
    expect(superRow.text()).toContain('Payee 1')
    expect(superRow.text()).toContain('$30.00')
    // Schedule side: series payee + due date.
    expect(superRow.text()).toContain('Rent Co')
    expect(superRow.text()).toContain('due 2026-08-15')
    expect(superRow.find('[data-test="accept"]').exists()).toBe(true)
    expect(superRow.find('[data-test="change"]').exists()).toBe(true)
  })

  it('renders the proposed super row unconditionally with no collapse button', () => {
    // With no generic base row beneath a proposed super row, there is nothing
    // to collapse back to, so the collapse affordance is removed entirely. The
    // super row renders regardless (issue #0025 collapse decision: REMOVE).
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [makeProposed(1)], loading: false },
      attachTo: document.body,
    })
    scrollToTop(wrapper)

    expect(wrapper.find('[data-test="super-row-1"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="collapse"]').exists()).toBe(false)
  })

  it('emits accept and change from the super row buttons', async () => {
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [makeProposed(1)], loading: false },
      attachTo: document.body,
    })
    scrollToTop(wrapper)

    await wrapper.find('[data-test="accept"]').trigger('click')
    expect(wrapper.emitted('accept')?.[0]?.[0]).toMatchObject({ id: 1 })

    await wrapper.find('[data-test="change"]').trigger('click')
    expect(wrapper.emitted('change')?.[0]?.[0]).toMatchObject({ id: 1 })
  })

  it('renders a matched indicator (not a super row) for an accepted link', () => {
    const entry = makeProposed(1)
    entry.reconciliation = { ...entry.reconciliation!, status: 'accepted' }
    entry.match_state = 'matched'
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [entry], loading: false },
      attachTo: document.body,
    })
    scrollToTop(wrapper)

    expect(wrapper.find('[data-test="super-row-1"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="matched"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="match-bill"]').exists()).toBe(false)
  })

  it('offers Unmatch on an accepted link and emits it with the entry (#0428)', async () => {
    const entry = makeProposed(1)
    entry.reconciliation = { ...entry.reconciliation!, status: 'accepted' }
    entry.match_state = 'matched'
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [entry], loading: false },
      attachTo: document.body,
    })
    scrollToTop(wrapper)

    const button = wrapper.get('[data-test="unmatch"]')
    expect(button.attributes('title')).toBe('Undo the match to Rent Co due 2026-08-15')
    await button.trigger('click')
    expect(wrapper.emitted('unmatch')?.[0]?.[0]).toMatchObject({ id: 1 })
  })

  it('shows a "Match to bill" affordance on an unmatched imported row', async () => {
    const entry = makeProposed(1)
    entry.reconciliation = null as never
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [entry], loading: false },
      attachTo: document.body,
    })
    scrollToTop(wrapper)

    const btn = wrapper.find('[data-test="match-bill"]')
    expect(btn.exists()).toBe(true)
    await btn.trigger('click')
    expect(wrapper.emitted('match')?.[0]?.[0]).toMatchObject({ id: 1 })
  })

  it('keeps the "Match to bill" button on an unmatched imported row (can_match persists)', () => {
    // A can_match row has no automatic expiry: the button stays until the row
    // is matched or deleted (issue #0021 lifecycle decision).
    const entry = makeProposed(1)
    entry.reconciliation = null as never
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [entry], loading: false },
      attachTo: document.body,
    })
    scrollToTop(wrapper)

    expect(wrapper.find('[data-test="match-bill"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="matched"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="super-row-1"]').exists()).toBe(false)
  })

  it('keeps zebra parity correct with proposed super-only and base rows', () => {
    // Issue #0025: a proposed entry contributes ONE super descriptor (no base
    // beneath it), so entry 1 (proposed) -> row 0 (super); entry 2 (plain) ->
    // row 1 (base). Parity follows the flat absolute descriptor index `idx % 2`
    // and stays correct under virtualization.
    const entries = [makeProposed(1), makeEntry(2)]
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries, loading: false },
      attachTo: document.body,
    })
    scrollToTop(wrapper)

    // Flat absolute index 0 is the super row -> even -> alt tint.
    const superRow = wrapper.find('[data-test="super-row-1"]')
    expect(superRow.classes().includes('lv-row--alt')).toBe(true)
    // Flat absolute index 1 is entry 2's base row -> odd -> no alt tint.
    const baseRow2 = wrapper.find('[data-test="lv-row-2"]')
    expect(baseRow2.classes().includes('lv-row--alt')).toBe(false)
    // The proposed entry has no base row of its own.
    expect(wrapper.find('[data-test="lv-row-1"]').exists()).toBe(false)
  })
})

// ---- Money-imported source (issue #0015) ------------------------------------

describe('money_imported source', () => {
  it('renders its own label, icon and data-status distinct from imported/manual', () => {
    const entry: LedgerEntry = {
      ...makeEntry(1),
      source: 'money_imported',
      status: 'money_imported',
      match_state: 'no_match',
    }
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [entry], loading: false },
      attachTo: document.body,
    })
    scrollToTop(wrapper)

    const row = wrapper.find('[data-test="lv-row-1"]')
    // The row's source data-status reflects the money status.
    expect(row.attributes('data-status')).toBe('money_imported')
    const source = row.find('.source')
    // Own label — distinct from "Imported"/"Manual".
    expect(source.attributes('aria-label')).toBe('From Money')
    expect(source.attributes('title')).toBe('From Money')
    // A source icon renders (the Money-specific Landmark).
    expect(source.find('.source-icon').exists()).toBe(true)
    // Not the edited variant.
    expect(source.classes().includes('edited')).toBe(false)
    // Money-imported rows are no_match (issue #0021): never offered a match.
    expect(wrapper.find('[data-test="match-bill"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="matched"]').exists()).toBe(false)
  })

  it('renders the edited marker for an edited money row with no matching', () => {
    const entry: LedgerEntry = {
      ...makeEntry(1),
      source: 'money_imported',
      status: 'money_imported_edited',
      match_state: 'no_match',
      original_amount: '-5.00',
      original_date: '2026-01-01',
      original_payee: 'Original',
    }
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [entry], loading: false },
      attachTo: document.body,
    })
    scrollToTop(wrapper)

    const source = wrapper.find('.source.edited')
    expect(source.exists()).toBe(true)
    // Edited variant label + tooltip carries the "original" summary.
    expect(source.attributes('aria-label')).toBe('Edited since import')
    expect(source.attributes('title')).toContain('original')
    expect(source.attributes('title')).toContain('Original')
    // Money rows stay no_match — no "Match to bill" even after an edit.
    expect(wrapper.find('[data-test="match-bill"]').exists()).toBe(false)
  })

  it('shows the matched indicator (not "Match to bill") for an accepted money row', () => {
    const entry: LedgerEntry = {
      ...makeProposed(1),
      source: 'money_imported',
      status: 'money_imported',
    }
    entry.reconciliation = { ...entry.reconciliation!, status: 'accepted' }
    entry.match_state = 'matched'
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [entry], loading: false },
      attachTo: document.body,
    })
    scrollToTop(wrapper)

    expect(wrapper.find('[data-test="match-bill"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="matched"]').exists()).toBe(true)
  })
})

describe('manual-entry match (issue #0035)', () => {
  function manualEntry(status: 'proposed' | 'accepted' | null): LedgerEntry {
    const entry: LedgerEntry = {
      ...makeEntry(1),
      source: 'imported',
      status: 'imported',
      match_state: 'can_match',
      amount: '-30.00',
      reconciliation: null,
    }
    if (status) {
      entry.manual_match = {
        link_id: 200,
        status,
        source: 'auto',
        manual_entry_id: status === 'proposed' ? 999 : null,
        manual_payee: status === 'proposed' ? 'Venmo' : null,
        manual_date: status === 'proposed' ? '2026-08-10' : null,
        manual_amount: status === 'proposed' ? '-30.00' : null,
      }
    }
    return entry
  }

  it('renders Accept/Unmatch (not "Match to bill") for a proposed manual match', async () => {
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [manualEntry('proposed')], loading: false },
      attachTo: document.body,
    })
    scrollToTop(wrapper)

    expect(wrapper.find('[data-test="manual-match-proposed"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="manual-accept"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="manual-unmatch"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="match-bill"]').exists()).toBe(false)
  })

  it('compares both transactions once and restores the manual row after unmatching', async () => {
    const imported = manualEntry('proposed')
    const manual = {
      ...makeEntry(999),
      date: '2026-08-10',
      amount: '-30.00',
      payee: 'Venmo',
    }
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [manual, imported], loading: false },
      attachTo: document.body,
    })
    scrollToTop(wrapper)

    const comparison = wrapper.get('[data-test="super-row-1"]')
    expect(comparison.get('.super-bank').text()).toContain('Payee 1')
    expect(comparison.get('.super-sched').text()).toContain('Manual entry')
    expect(comparison.get('.super-sched').text()).toContain('Venmo')
    expect(comparison.get('.super-sched').text()).toContain('-$30.00')
    expect(comparison.get('.super-sched').text()).toContain('2026-08-10')
    expect(wrapper.find('[data-test="lv-row-1"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="lv-row-999"]').exists()).toBe(false)
    expect(comparison.element.getAttribute('style')).toContain('height: 66px')

    await wrapper.setProps({ entries: [manual, manualEntry(null)] })
    expect(wrapper.find('[data-test="super-row-1"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="lv-row-1"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="lv-row-999"]').exists()).toBe(true)
  })

  it('shows a manual comparison when the candidate is outside the loaded page', () => {
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [manualEntry('proposed')], loading: false },
      attachTo: document.body,
    })
    scrollToTop(wrapper)
    expect(wrapper.get('[data-test="super-row-1"]').text()).toContain('Venmo')
    expect(wrapper.find('[data-test="lv-row-1"]').exists()).toBe(false)
  })

  it('emits manual-accept and manual-unmatch with the entry', async () => {
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [manualEntry('proposed')], loading: false },
      attachTo: document.body,
    })
    scrollToTop(wrapper)

    await wrapper.find('[data-test="manual-accept"]').trigger('click')
    expect(wrapper.emitted('manual-accept')?.[0]?.[0]).toMatchObject({ id: 1 })

    await wrapper.find('[data-test="manual-unmatch"]').trigger('click')
    expect(wrapper.emitted('manual-unmatch')?.[0]?.[0]).toMatchObject({ id: 1 })
  })

  it('renders a distinct matched indicator for an accepted manual match', () => {
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [manualEntry('accepted')], loading: false },
      attachTo: document.body,
    })
    scrollToTop(wrapper)

    // Visually distinct from matched-to-a-bill (data-test matched-manual).
    expect(wrapper.find('[data-test="matched-manual"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="matched"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="manual-match-proposed"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="match-bill"]').exists()).toBe(false)
  })

  it('shows "Match to bill" when there is no manual match', () => {
    const wrapper = mount(LedgerVirtualScroll, {
      props: { entries: [manualEntry(null)], loading: false },
      attachTo: document.body,
    })
    scrollToTop(wrapper)

    expect(wrapper.find('[data-test="match-bill"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="manual-match-proposed"]').exists()).toBe(false)
  })
})
