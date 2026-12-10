import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { saveGridLayout } from '@/api/gridLayouts'
import GridCells from '@/components/grid/GridCells'
import GridHeaderCells from '@/components/grid/GridHeaderCells.vue'
import { RESIZE_STEP, useGridColumns } from '@/components/grid/useGridColumns'
import { useGridLayoutsStore } from '@/stores/gridLayouts'
import type { GridColumnDef, GridLayout } from '@/utils/gridColumns'

vi.mock('@/api/gridLayouts', () => ({
  listGridLayouts: vi.fn(),
  saveGridLayout: vi.fn(),
  deleteGridLayout: vi.fn(),
}))

const DEFS: GridColumnDef[] = [
  { id: 'select', label: '', width: 24, minWidth: 24, fixed: 'start' },
  { id: 'a', label: 'Alpha', width: 50, minWidth: 40 },
  { id: 'b', label: 'Beta', width: 80, minWidth: 60, flex: 1, align: 'end' },
  { id: 'c', label: 'Gamma', width: 50, minWidth: 40, srOnlyLabel: true },
]

function mountGrid(layout?: GridLayout) {
  if (layout) useGridLayoutsStore().layouts = { ledger: layout }
  let grid!: ReturnType<typeof useGridColumns>
  const wrapper = mount(
    defineComponent({
      setup() {
        grid = useGridColumns('ledger', DEFS, { gap: 8, padding: 0 })
        return () =>
          h('div', [
            h('div', { class: 'head', style: grid.rowStyle.value }, [
              h(
                GridHeaderCells,
                { grid },
                { a: () => h('button', { class: 'sort' }, 'A') },
              ),
            ]),
            h(
              'div',
              { class: 'row', style: grid.rowStyle.value },
              h(
                GridCells,
                { columns: grid.columns.value },
                {
                  select: () => h('input', { type: 'checkbox' }),
                  a: () => h('span', 'A'),
                  b: () => h('span', 'B'),
                  c: () => h('span', 'C'),
                },
              ),
            ),
          ])
      },
    }),
    { attachTo: document.body },
  )
  return { wrapper, grid }
}

/** jsdom draws nothing, so give every header cell a measured width. */
function measure(width: number) {
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
    width,
  } as DOMRect)
}

function pointer(type: string, clientX: number) {
  return new MouseEvent(type, { bubbles: true, button: 0, clientX })
}

const tracks = (wrapper: ReturnType<typeof mountGrid>['wrapper']) =>
  (wrapper.get('.row').element as HTMLElement).style.gridTemplateColumns

beforeEach(() => {
  vi.resetAllMocks()
  vi.restoreAllMocks()
  vi.mocked(saveGridLayout).mockImplementation(async (_id, layout) => ({
    order: layout.order ?? [],
    hidden: layout.hidden ?? [],
    widths: layout.widths ?? {},
    updated_at: '2026-11-03T00:00:00Z',
  }))
})

describe('GridCells and GridHeaderCells', () => {
  it('render header and cells in column order, skipping hidden columns', () => {
    const { wrapper } = mountGrid({ order: ['c', 'a', 'b'], hidden: ['a'] })
    expect(wrapper.findAll('.row > span').map((s) => s.text())).toEqual(['C', 'B'])
    const head = wrapper.findAll('.head > .mn-grid-head-cell')
    expect(head.map((c) => c.attributes('data-column'))).toEqual(['select', 'c', 'b'])
  })

  it('aligns header cells and keeps screen-reader-only labels', () => {
    const { wrapper } = mountGrid()
    const head = wrapper.findAll('.head > .mn-grid-head-cell')
    expect(head[2].classes()).toContain('mn-grid-align-end')
    expect(head[3].find('.mn-sr-only').text()).toBe('Gamma')
  })
})

describe('resizing a column (#0438)', () => {
  it('gives every movable column a focusable separator, and none to fixed ones', () => {
    const { wrapper } = mountGrid()
    expect(wrapper.find('[data-test="resize-select"]').exists()).toBe(false)
    const divider = wrapper.get('[data-test="resize-b"]')
    expect(divider.attributes()).toMatchObject({
      role: 'separator',
      tabindex: '0',
      'aria-orientation': 'vertical',
      'aria-label': 'Resize Beta column',
      'aria-valuemin': '60',
    })
  })

  it('follows the pointer while dragging and saves once, on release', async () => {
    const { wrapper } = mountGrid()
    measure(100)
    const divider = wrapper.get('[data-test="resize-b"]').element
    divider.dispatchEvent(pointer('pointerdown', 500))
    divider.dispatchEvent(pointer('pointermove', 520))
    divider.dispatchEvent(pointer('pointermove', 560))
    await flushPromises()
    // The rows follow the drag before anything is saved.
    expect(tracks(wrapper)).toBe('24px 50px 160px 50px 36px')
    expect(saveGridLayout).not.toHaveBeenCalled()

    divider.dispatchEvent(pointer('pointerup', 560))
    divider.dispatchEvent(pointer('click', 560))
    await flushPromises()
    expect(saveGridLayout).toHaveBeenCalledTimes(1)
    expect(saveGridLayout).toHaveBeenCalledWith('ledger', { widths: { b: 160 } })
    expect(tracks(wrapper)).toBe('24px 50px 160px 50px 36px')
  })

  it('never drags a column below its minimum width', async () => {
    const { wrapper } = mountGrid()
    measure(100)
    const divider = wrapper.get('[data-test="resize-b"]').element
    divider.dispatchEvent(pointer('pointerdown', 500))
    divider.dispatchEvent(pointer('pointermove', 100))
    divider.dispatchEvent(pointer('pointerup', 100))
    await flushPromises()
    expect(saveGridLayout).toHaveBeenCalledWith('ledger', { widths: { b: 60 } })
  })

  it('a click without a drag writes nothing and does not reach the header', async () => {
    const { wrapper } = mountGrid()
    const sorted = vi.fn()
    wrapper.get('.head').element.addEventListener('click', sorted)
    const divider = wrapper.get('[data-test="resize-a"]').element
    divider.dispatchEvent(pointer('pointerdown', 10))
    divider.dispatchEvent(pointer('pointerup', 10))
    divider.dispatchEvent(pointer('click', 10))
    await flushPromises()
    expect(saveGridLayout).not.toHaveBeenCalled()
    expect(sorted).not.toHaveBeenCalled()
  })

  it('double-click resets the column to its default width', async () => {
    const { wrapper } = mountGrid({ widths: { b: 300, a: 70 } })
    expect(tracks(wrapper)).toBe('24px 70px 300px 50px 36px')
    await wrapper.get('[data-test="resize-b"]').trigger('dblclick')
    await flushPromises()
    expect(saveGridLayout).toHaveBeenCalledWith('ledger', { widths: { a: 70 } })
    expect(tracks(wrapper)).toBe('24px 70px minmax(80px, 1fr) 50px 36px')
  })

  it('arrow keys step the width and save once the keys go quiet', async () => {
    vi.useFakeTimers()
    try {
      const { wrapper } = mountGrid({ widths: { a: 100 } })
      const divider = wrapper.get('[data-test="resize-a"]')
      await divider.trigger('keydown', { key: 'ArrowRight' })
      await divider.trigger('keydown', { key: 'ArrowRight' })
      await divider.trigger('keydown', { key: 'ArrowLeft' })
      expect(tracks(wrapper)).toBe(
        `24px ${100 + RESIZE_STEP}px minmax(80px, 1fr) 50px 36px`,
      )
      expect(saveGridLayout).not.toHaveBeenCalled()
      await vi.runAllTimersAsync()
      expect(saveGridLayout).toHaveBeenCalledTimes(1)
      expect(saveGridLayout).toHaveBeenCalledWith('ledger', {
        widths: { a: 100 + RESIZE_STEP },
      })
    } finally {
      vi.useRealTimers()
    }
  })

  it('a resized column keeps its width while the others stay flexible', async () => {
    const { wrapper, grid } = mountGrid()
    grid.previewWidth('a', 90)
    grid.commitWidths()
    await flushPromises()
    expect(tracks(wrapper)).toBe('24px 90px minmax(80px, 1fr) 50px 36px')
    // Wider than the frame: the minimum width grows, so the frame scrolls.
    // Every column's floor, the gaps, and the chooser's gutter after a last gap.
    expect(grid.minWidth.value).toBe(24 + 90 + 80 + 50 + 4 * 8 + 36)
  })
})
