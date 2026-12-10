import { computed, ref, toValue, type MaybeRefOrGetter } from 'vue'

import { useGridLayoutsStore } from '@/stores/gridLayouts'
import {
  clampWidth,
  columnOrder,
  gridMinWidth,
  resolveColumns,
  trackList,
  type GridBox,
  type GridColumnDef,
  type GridLayout,
} from '@/utils/gridColumns'

/** Every grid that has column controls (#0435). Saved layouts are keyed by it. */
export type GridId =
  'ledger' | 'ledger-search' | 'bills' | 'accounts' | 'forecast' | 'chat-history'

/** One Left/Right arrow press on a column divider, in px (#0438). */
export const RESIZE_STEP = 16

/**
 * An empty track after the last column, under the column chooser's button
 * (#0439), so the button never covers a header label.
 */
export const CHOOSER_GUTTER = 36

/**
 * One grid's columns, resolved from its definitions and the open file's saved
 * layout. The header and rows render from `columns`; both bind `rowStyle` so
 * they share a track list and the same minimum width. Resizing writes a draft
 * width that the rows follow at once, and saves it once, on `commitWidths`.
 * The chooser reads `movableColumns` and writes through `applyChooser`.
 */
export function useGridColumns(
  gridId: GridId,
  defs: MaybeRefOrGetter<GridColumnDef[]>,
  box: GridBox,
) {
  const store = useGridLayoutsStore()
  const saved = computed<GridLayout>(() => store.layouts[gridId] ?? {})
  // Widths changed by a drag or arrow keys that are not saved yet.
  const draft = ref<Record<string, number>>({})

  const layout = computed<GridLayout>(() => ({
    ...saved.value,
    widths: { ...saved.value.widths, ...draft.value },
  }))
  const columns = computed(() => resolveColumns(toValue(defs), layout.value))
  const tracks = computed(() => `${trackList(columns.value)} ${CHOOSER_GUTTER}px`)
  const minWidth = computed(
    () => gridMinWidth(columns.value, box) + box.gap + CHOOSER_GUTTER,
  )

  /** Every movable column, hidden ones included, in the current order. */
  const movableColumns = computed(() => {
    const all = toValue(defs)
    return columnOrder(all, saved.value.order).map((id) =>
      all.find((d) => d.id === id)!,
    )
  })
  /** The movable columns this layout hides, as the grid draws it. */
  const hiddenIds = computed(() => {
    const shown = new Set(columns.value.map((c) => c.id))
    return movableColumns.value.filter((c) => !shown.has(c.id)).map((c) => c.id)
  })
  const rowStyle = computed(() => ({
    gridTemplateColumns: tracks.value,
    minWidth: `${minWidth.value}px`,
    '--mn-grid-gap': `${box.gap}px`,
  }))

  function definition(id: string): GridColumnDef | undefined {
    return toValue(defs).find((d) => d.id === id && !d.fixed)
  }

  /** Show `width` for a column now, without saving it. */
  function previewWidth(id: string, width: number): void {
    const def = definition(id)
    if (!def) return
    draft.value = { ...draft.value, [id]: clampWidth(def, width) }
  }

  /** Save the drafted widths: one layout write. */
  function commitWidths(): void {
    if (!Object.keys(draft.value).length) return
    const next: GridLayout = { ...saved.value, widths: layout.value.widths }
    draft.value = {}
    void store.save(gridId, next)
  }

  /** Forget a column's width, so it takes its default track again. */
  function resetWidth(id: string): void {
    if (!definition(id)) return
    const widths = { ...layout.value.widths }
    delete widths[id]
    draft.value = {}
    void store.save(gridId, { ...saved.value, widths })
  }

  /** Save the chooser's order and visibility, keeping saved widths. */
  function applyChooser(order: string[], hidden: string[]): void {
    void store.save(gridId, { ...saved.value, order, hidden })
  }

  /** Forget the grid's layout: default order, visibility and widths. */
  function resetLayout(): void {
    draft.value = {}
    void store.reset(gridId)
  }

  return {
    gridId,
    columns,
    tracks,
    minWidth,
    rowStyle,
    previewWidth,
    commitWidths,
    resetWidth,
    movableColumns,
    hiddenIds,
    applyChooser,
    resetLayout,
  }
}

export type GridColumns = ReturnType<typeof useGridColumns>
