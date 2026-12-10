<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'

import { RESIZE_STEP, type GridColumns } from '@/components/grid/useGridColumns'
import { MAX_COLUMN_WIDTH, type ResolvedColumn } from '@/utils/gridColumns'

/**
 * A grid's header cells, one per visible column in order. Each cell shows the
 * column's label unless the grid fills its named slot (a sort button, a
 * select-all box). Every movable column has a divider on its right edge that
 * resizes it (#0438): drag it, double-click it to reset, or focus it and use
 * the Left and Right arrow keys.
 */
const props = withDefaults(
  defineProps<{
    grid: GridColumns
    /** `th` inside a table's header row; `div` elsewhere. */
    tag?: 'div' | 'th' | 'span'
  }>(),
  { tag: 'div' },
)

/** Keyboard resizes are saved once the keys go quiet, not on every press. */
const KEY_SAVE_DELAY_MS = 500

const dragging = ref<string | null>(null)
let keySave: ReturnType<typeof setTimeout> | null = null
let endDrag: (() => void) | null = null

function drawnWidth(divider: HTMLElement, column: ResolvedColumn): number {
  if (column.resized) return column.floor
  const cell = divider.parentElement
  const width = cell?.getBoundingClientRect().width ?? 0
  return width > 0 ? width : column.floor
}

function startDrag(event: PointerEvent, column: ResolvedColumn): void {
  if (event.button !== 0) return
  event.preventDefault()
  const divider = event.currentTarget as HTMLElement
  const startX = event.clientX
  const startWidth = drawnWidth(divider, column)
  let moved = false
  divider.setPointerCapture?.(event.pointerId)
  dragging.value = column.id
  document.body.classList.add('mn-grid-resizing')

  const move = (e: PointerEvent) => {
    moved = true
    props.grid.previewWidth(column.id, startWidth + (e.clientX - startX))
  }
  const up = () => {
    endDrag?.()
    // One layout write per drag, on release.
    if (moved) props.grid.commitWidths()
  }
  endDrag = () => {
    divider.removeEventListener('pointermove', move)
    divider.removeEventListener('pointerup', up)
    divider.removeEventListener('pointercancel', up)
    dragging.value = null
    document.body.classList.remove('mn-grid-resizing')
    endDrag = null
  }
  divider.addEventListener('pointermove', move)
  divider.addEventListener('pointerup', up)
  divider.addEventListener('pointercancel', up)
}

function onKey(event: KeyboardEvent, column: ResolvedColumn): void {
  const step =
    event.key === 'ArrowRight'
      ? RESIZE_STEP
      : event.key === 'ArrowLeft'
        ? -RESIZE_STEP
        : 0
  if (!step) return
  event.preventDefault()
  const divider = event.currentTarget as HTMLElement
  props.grid.previewWidth(column.id, drawnWidth(divider, column) + step)
  if (keySave) clearTimeout(keySave)
  keySave = setTimeout(flushKeys, KEY_SAVE_DELAY_MS)
}

function flushKeys(): void {
  if (keySave) clearTimeout(keySave)
  keySave = null
  props.grid.commitWidths()
}

onBeforeUnmount(() => {
  endDrag?.()
  if (keySave) flushKeys()
})
</script>

<template>
  <component
    :is="tag"
    v-for="column in grid.columns.value"
    :key="column.id"
    class="mn-grid-head-cell"
    :class="`mn-grid-align-${column.align ?? 'start'}`"
    :scope="tag === 'th' ? 'col' : undefined"
    :data-column="column.id"
  >
    <slot :name="column.id" :column="column">
      <span v-if="column.srOnlyLabel" class="mn-sr-only">{{ column.label }}</span>
      <template v-else>{{ column.label }}</template>
    </slot>
    <div
      v-if="!column.fixed"
      class="mn-grid-resizer"
      :class="{ 'mn-grid-resizer--active': dragging === column.id }"
      role="separator"
      aria-orientation="vertical"
      :aria-label="`Resize ${column.label} column`"
      :aria-valuenow="column.floor"
      :aria-valuemin="column.minWidth"
      :aria-valuemax="MAX_COLUMN_WIDTH"
      tabindex="0"
      :data-test="`resize-${column.id}`"
      @pointerdown="startDrag($event, column)"
      @click.stop.prevent
      @dblclick.stop.prevent="grid.resetWidth(column.id)"
      @keydown="onKey($event, column)"
      @blur="keySave && flushKeys()"
    />
  </component>
</template>
