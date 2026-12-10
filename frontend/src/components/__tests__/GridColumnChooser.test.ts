import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { deleteGridLayout, saveGridLayout } from '@/api/gridLayouts'
import GridCells from '@/components/grid/GridCells'
import GridColumnChooser from '@/components/grid/GridColumnChooser.vue'
import { useGridColumns } from '@/components/grid/useGridColumns'
import { useGridLayoutsStore } from '@/stores/gridLayouts'
import type { GridColumnDef, GridLayout } from '@/utils/gridColumns'

vi.mock('@/api/gridLayouts', () => ({
  listGridLayouts: vi.fn(),
  saveGridLayout: vi.fn(),
  deleteGridLayout: vi.fn(),
}))

const DEFS: GridColumnDef[] = [
  { id: 'select', label: '', width: 24, minWidth: 24, fixed: 'start' },
  { id: 'date', label: 'Date', width: 80, minWidth: 60 },
  { id: 'payee', label: 'Payee', width: 160, minWidth: 80, flex: 1 },
  { id: 'amount', label: 'Amount', width: 100, minWidth: 60 },
  { id: 'actions', label: 'Actions', width: 90, minWidth: 90, fixed: 'end' },
]

// jsdom has no modal dialogs; model `open` the way a browser does.
beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) {
    this.setAttribute('open', '')
  }
  HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) {
    this.removeAttribute('open')
  }
  vi.resetAllMocks()
  vi.mocked(saveGridLayout).mockImplementation(async (_id, layout) => ({
    order: layout.order ?? [],
    hidden: layout.hidden ?? [],
    widths: layout.widths ?? {},
    updated_at: '2026-11-03T00:00:00Z',
  }))
  vi.mocked(deleteGridLayout).mockResolvedValue(undefined)
})
afterEach(() => {
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

function mountChooser(
  layout?: GridLayout,
  defs: GridColumnDef[] = DEFS,
  gridId: 'ledger' | 'bills' = 'ledger',
) {
  if (layout) useGridLayoutsStore().layouts = { [gridId]: layout }
  return mount(
    defineComponent({
      setup() {
        const grid = useGridColumns(gridId, defs, { gap: 8, padding: 0 })
        return () =>
          h('div', [
            h(GridColumnChooser, { grid }),
            h(
              'div',
              { class: 'row' },
              h(
                GridCells,
                { columns: grid.columns.value },
                {
                  select: () => h('i', 'S'),
                  date: () => h('i', 'D'),
                  payee: () => h('i', 'P'),
                  amount: () => h('i', 'A'),
                  actions: () => h('i', 'X'),
                },
              ),
            ),
          ])
      },
    }),
    { attachTo: document.body },
  )
}

type Wrapper = ReturnType<typeof mountChooser>
const rows = (w: Wrapper) =>
  w.findAll('[data-test^="chooser-row-"]').map((r) => r.attributes('data-column'))
const drawn = (w: Wrapper) => w.findAll('.row > i').map((c) => c.text())
const dialogOpen = (w: Wrapper) =>
  w.get('[data-test="column-chooser"]').attributes('open') !== undefined

async function openChooser(w: Wrapper) {
  await w.get('[data-test="choose-columns"]').trigger('click')
  await flushPromises()
}

describe('the column chooser (#0439)', () => {
  it('is an icon button labelled "Choose columns"', () => {
    const w = mountChooser()
    const button = w.get('[data-test="choose-columns"]')
    expect(button.attributes('aria-label')).toBe('Choose columns')
    expect(button.find('svg').exists()).toBe(true)
    expect(dialogOpen(w)).toBe(false)
  })

  it('lists only the movable columns, in their current order, hidden ones included', async () => {
    const w = mountChooser({ order: ['amount', 'date', 'payee'], hidden: ['date'] })
    await openChooser(w)
    expect(dialogOpen(w)).toBe(true)
    expect(rows(w)).toEqual(['amount', 'date', 'payee'])
    const shown = (id: string) =>
      (w.get(`[data-test="chooser-show-${id}"]`).element as HTMLInputElement).checked
    expect([shown('amount'), shown('date'), shown('payee')]).toEqual([
      true,
      false,
      true,
    ])
    expect(w.find('[data-test="chooser-row-select"]').exists()).toBe(false)
    expect(w.find('[data-test="chooser-row-actions"]').exists()).toBe(false)
  })

  it('saves order and visibility, keeps widths, and leaves fixed columns in place', async () => {
    const w = mountChooser({ widths: { payee: 220 } })
    await openChooser(w)
    await w.get('[data-test="chooser-down-date"]').trigger('click')
    await w.get('[data-test="chooser-up-amount"]').trigger('click')
    await w.get('[data-test="chooser-show-payee"]').setValue(false)
    expect(rows(w)).toEqual(['payee', 'amount', 'date'])
    // Nothing changes on the grid until Save.
    expect(drawn(w)).toEqual(['S', 'D', 'P', 'A', 'X'])

    await w.get('[data-test="column-chooser-save"]').trigger('click')
    await flushPromises()
    expect(saveGridLayout).toHaveBeenCalledWith('ledger', {
      widths: { payee: 220 },
      order: ['payee', 'amount', 'date'],
      hidden: ['payee'],
    })
    expect(drawn(w)).toEqual(['S', 'A', 'D', 'X'])
    expect(dialogOpen(w)).toBe(false)
  })

  it('keeps at least one column visible', async () => {
    const w = mountChooser({ hidden: ['date', 'payee'] })
    await openChooser(w)
    const last = w.get('[data-test="chooser-show-amount"]')
    expect((last.element as HTMLInputElement).checked).toBe(true)
    expect(last.attributes('disabled')).toBeDefined()
    await w.get('[data-test="chooser-show-date"]').setValue(true)
    expect(last.attributes('disabled')).toBeUndefined()
  })

  it('Cancel and Escape discard changes and return focus to the button', async () => {
    const w = mountChooser()
    const button = w.get('[data-test="choose-columns"]').element as HTMLElement
    for (const dismiss of ['cancel', 'escape'] as const) {
      await openChooser(w)
      await w.get('[data-test="chooser-show-date"]').setValue(false)
      await w.get('[data-test="chooser-down-date"]').trigger('click')
      if (dismiss === 'cancel') {
        await w.get('[data-test="column-chooser-cancel"]').trigger('click')
      } else {
        // A browser fires `cancel` on the dialog when Escape is pressed.
        await w.get('[data-test="column-chooser"]').trigger('cancel')
      }
      expect(dialogOpen(w)).toBe(false)
      expect(document.activeElement).toBe(button)
      expect(saveGridLayout).not.toHaveBeenCalled()
      await openChooser(w)
      expect(rows(w)).toEqual(['date', 'payee', 'amount'])
      await w.get('[data-test="column-chooser-cancel"]').trigger('click')
    }
  })

  it('Reset to default forgets order, visibility and widths', async () => {
    const w = mountChooser({
      order: ['amount'],
      hidden: ['date'],
      widths: { payee: 300 },
    })
    // `date` is hidden; the omitted `payee` returns after `date`, before `amount`.
    expect(drawn(w)).toEqual(['S', 'P', 'A', 'X'])
    await openChooser(w)
    await w.get('[data-test="column-chooser-reset"]').trigger('click')
    await flushPromises()
    expect(deleteGridLayout).toHaveBeenCalledWith('ledger')
    expect(drawn(w)).toEqual(['S', 'D', 'P', 'A', 'X'])
    expect(dialogOpen(w)).toBe(false)
  })

  it('moves focus with a moved row so the keyboard can keep moving it', async () => {
    const w = mountChooser()
    await openChooser(w)
    const down = w.get('[data-test="chooser-down-date"]')
    ;(down.element as HTMLElement).focus()
    await down.trigger('click')
    await flushPromises()
    expect(document.activeElement).toBe(
      w.get('[data-test="chooser-down-date"]').element,
    )
    await w.get('[data-test="chooser-down-date"]').trigger('click')
    await flushPromises()
    // At the bottom, focus falls back to the row's other move button.
    expect(rows(w)).toEqual(['payee', 'amount', 'date'])
    expect(document.activeElement).toBe(w.get('[data-test="chooser-up-date"]').element)
  })

  it('reorders by dragging a row’s handle', async () => {
    const w = mountChooser()
    await openChooser(w)
    // Rows are 30px tall from y=0, wherever each one currently is.
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(
      function (this: HTMLElement) {
        const index = Array.from(this.parentElement?.children ?? []).indexOf(this)
        return { top: index * 30, height: 30 } as DOMRect
      },
    )
    const grip = w.get('[data-test="chooser-grip-date"]').element
    const at = (type: string, clientY: number) =>
      grip.dispatchEvent(new MouseEvent(type, { bubbles: true, button: 0, clientY }))
    at('pointerdown', 10)
    at('pointermove', 50)
    await flushPromises()
    expect(rows(w)).toEqual(['payee', 'date', 'amount'])
    at('pointermove', 85)
    at('pointerup', 85)
    await flushPromises()
    expect(rows(w)).toEqual(['payee', 'amount', 'date'])
  })

  it('offers an always-shown column to move but not to hide', async () => {
    const w = mountChooser(
      undefined,
      [
        { id: 'payee', label: 'Payee', width: 160, minWidth: 80 },
        { id: 'amount', label: 'Amount', width: 100, minWidth: 60 },
        {
          id: 'actions',
          label: 'Actions',
          width: 260,
          minWidth: 260,
          alwaysShown: true,
        },
      ],
      'bills',
    )
    await w.get('[data-test="choose-columns"]').trigger('click')
    const actions = w.get('[data-test="chooser-show-actions"]')
    expect((actions.element as HTMLInputElement).checked).toBe(true)
    expect(actions.attributes('disabled')).toBeDefined()
    expect(actions.attributes('title')).toBe('Always shown')
    await w.get('[data-test="chooser-up-actions"]').trigger('click')
    await w.get('[data-test="column-chooser-save"]').trigger('click')
    await flushPromises()
    expect(saveGridLayout).toHaveBeenCalledWith('bills', {
      order: ['payee', 'actions', 'amount'],
      hidden: [],
    })
  })

  it('traps Tab inside the dialog', async () => {
    const w = mountChooser()
    await openChooser(w)
    const save = w.get('[data-test="column-chooser-save"]').element as HTMLElement
    save.focus()
    await w.get('[data-test="column-chooser"]').trigger('keydown', { key: 'Tab' })
    const first = w.get('[data-test="column-chooser-close"]').element
    expect(document.activeElement).toBe(first)
  })
})
