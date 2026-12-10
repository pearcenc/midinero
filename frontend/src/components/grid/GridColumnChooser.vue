<script setup lang="ts">
import { ArrowDown, ArrowUp, Columns3Cog, GripVertical, X } from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, ref, useId } from 'vue'

import type { GridColumns } from '@/components/grid/useGridColumns'

/**
 * The column chooser (#0439): an icon button at the grid's top-right corner,
 * outside its horizontal scroll, that opens a dialog listing the movable
 * columns in their current order. Each can be shown or hidden and moved, by
 * dragging its handle or with its move buttons. Save writes the layout;
 * Cancel and Escape discard; Reset to default forgets the grid's layout.
 */
const props = defineProps<{ grid: GridColumns }>()

const id = useId()
const dialog = ref<HTMLDialogElement | null>(null)
const trigger = ref<HTMLButtonElement | null>(null)
const list = ref<HTMLElement | null>(null)

const order = ref<string[]>([])
const hidden = ref(new Set<string>())
const dragging = ref<string | null>(null)

const labels = computed(
  () => new Map(props.grid.movableColumns.value.map((c) => [c.id, c.label])),
)
// Columns that move but never hide, such as a row's actions.
const locked = computed(
  () =>
    new Set(
      props.grid.movableColumns.value.filter((c) => c.alwaysShown).map((c) => c.id),
    ),
)
const visibleCount = computed(
  () => order.value.filter((c) => !hidden.value.has(c)).length,
)

function open(): void {
  order.value = props.grid.movableColumns.value.map((c) => c.id)
  hidden.value = new Set(props.grid.hiddenIds.value)
  if (dialog.value && !dialog.value.open) dialog.value.showModal()
  void nextTick(() =>
    dialog.value?.querySelector<HTMLElement>('input:not([disabled])')?.focus(),
  )
}

function close(): void {
  endDrag?.()
  if (dialog.value?.open) {
    dialog.value.close()
    trigger.value?.focus()
  }
}

function toggle(column: string): void {
  if (locked.value.has(column)) return
  const next = new Set(hidden.value)
  if (next.has(column)) next.delete(column)
  // At least one column stays visible.
  else if (visibleCount.value > 1) next.add(column)
  hidden.value = next
}

function move(from: number, to: number): void {
  if (to < 0 || to >= order.value.length || from === to) return
  const next = [...order.value]
  const [item] = next.splice(from, 1)
  next.splice(to, 0, item)
  order.value = next
}

async function moveAndKeepFocus(index: number, delta: number, which: string) {
  const column = order.value[index]
  move(index, index + delta)
  await nextTick()
  // Keep focus on the same button of the moved row, or its other button at an end.
  const row = list.value?.querySelector(`[data-column="${column}"]`)
  const target =
    row?.querySelector<HTMLButtonElement>(`[data-move="${which}"]:not([disabled])`) ??
    row?.querySelector<HTMLButtonElement>('[data-move]:not([disabled])')
  target?.focus()
}

// ---- pointer reordering: drag a row by its handle --------------------------

let endDrag: (() => void) | null = null

function startDrag(event: PointerEvent, column: string): void {
  if (event.button !== 0) return
  event.preventDefault()
  const handle = event.currentTarget as HTMLElement
  handle.setPointerCapture?.(event.pointerId)
  dragging.value = column
  const moveTo = (e: PointerEvent) => {
    // The dragged row goes after every other row whose middle is above the
    // pointer; counting the dragged row itself would make it overshoot.
    const others = Array.from(
      list.value?.querySelectorAll<HTMLElement>('[data-column]') ?? [],
    ).filter((row) => row.dataset.column !== column)
    const target = others.filter((row) => {
      const r = row.getBoundingClientRect()
      return r.top + r.height / 2 < e.clientY
    }).length
    move(order.value.indexOf(column), target)
  }
  const up = () => endDrag?.()
  endDrag = () => {
    handle.removeEventListener('pointermove', moveTo)
    handle.removeEventListener('pointerup', up)
    handle.removeEventListener('pointercancel', up)
    dragging.value = null
    endDrag = null
  }
  handle.addEventListener('pointermove', moveTo)
  handle.addEventListener('pointerup', up)
  handle.addEventListener('pointercancel', up)
}

// ---- the dialog's own keyboard behaviour -----------------------------------

function trapTab(event: KeyboardEvent): void {
  const focusable = Array.from(
    dialog.value?.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled])',
    ) ?? [],
  )
  if (!focusable.length) return
  event.preventDefault()
  const current = focusable.indexOf(document.activeElement as HTMLElement)
  const next =
    (current + (event.shiftKey ? -1 : 1) + focusable.length) % focusable.length
  focusable[next].focus()
}

function save(): void {
  props.grid.applyChooser(order.value, [...hidden.value])
  close()
}

function reset(): void {
  props.grid.resetLayout()
  close()
}

onBeforeUnmount(() => endDrag?.())
</script>

<template>
  <div class="mn-grid-chooser">
    <button
      ref="trigger"
      type="button"
      class="mn-grid-chooser-button"
      aria-label="Choose columns"
      title="Choose columns"
      aria-haspopup="dialog"
      :aria-controls="`${id}-columns`"
      data-test="choose-columns"
      @click="open"
    >
      <Columns3Cog :size="15" aria-hidden="true" />
    </button>
    <dialog
      :id="`${id}-columns`"
      ref="dialog"
      class="mn-dialog mn-dialog--sm mn-grid-chooser-dialog"
      :aria-labelledby="`${id}-title`"
      data-test="column-chooser"
      @cancel.prevent="close"
      @keydown.tab="trapTab"
    >
      <header class="mn-dialog-header">
        <h2 :id="`${id}-title`" class="mn-section-title">Choose columns</h2>
        <button
          type="button"
          class="mn-dialog-close"
          aria-label="Close"
          data-test="column-chooser-close"
          @click="close"
        >
          <X :size="16" aria-hidden="true" />
        </button>
      </header>
      <p class="mn-grid-chooser-hint">
        Tick the columns to show. Drag a column, or use its arrows, to move it.
      </p>
      <ol ref="list" class="mn-grid-chooser-list">
        <li
          v-for="(column, index) in order"
          :key="column"
          :data-column="column"
          :data-test="`chooser-row-${column}`"
          :class="{ 'is-dragging': dragging === column }"
        >
          <!-- Pointer-only: the move buttons are the keyboard path. -->
          <span
            class="mn-grid-chooser-grip"
            aria-hidden="true"
            :title="`Drag to move ${labels.get(column)}`"
            :data-test="`chooser-grip-${column}`"
            @pointerdown="startDrag($event, column)"
          >
            <GripVertical :size="15" aria-hidden="true" />
          </span>
          <label class="mn-grid-chooser-check">
            <input
              type="checkbox"
              :checked="!hidden.has(column)"
              :disabled="
                locked.has(column) || (!hidden.has(column) && visibleCount === 1)
              "
              :title="
                locked.has(column)
                  ? 'Always shown'
                  : !hidden.has(column) && visibleCount === 1
                    ? 'At least one column stays visible'
                    : undefined
              "
              :data-test="`chooser-show-${column}`"
              @change="toggle(column)"
            />
            {{ labels.get(column) }}
          </label>
          <button
            type="button"
            class="mn-btn mn-btn--sm mn-btn--ghost"
            :aria-label="`Move ${labels.get(column)} up`"
            :disabled="index === 0"
            data-move="up"
            :data-test="`chooser-up-${column}`"
            @click="moveAndKeepFocus(index, -1, 'up')"
          >
            <ArrowUp :size="13" aria-hidden="true" />
          </button>
          <button
            type="button"
            class="mn-btn mn-btn--sm mn-btn--ghost"
            :aria-label="`Move ${labels.get(column)} down`"
            :disabled="index === order.length - 1"
            data-move="down"
            :data-test="`chooser-down-${column}`"
            @click="moveAndKeepFocus(index, 1, 'down')"
          >
            <ArrowDown :size="13" aria-hidden="true" />
          </button>
        </li>
      </ol>
      <footer class="mn-dialog-actions mn-grid-chooser-actions">
        <button
          type="button"
          class="mn-btn mn-btn--ghost"
          data-test="column-chooser-reset"
          @click="reset"
        >
          Reset to default
        </button>
        <span class="mn-grid-chooser-spacer" />
        <button
          type="button"
          class="mn-btn"
          data-test="column-chooser-cancel"
          @click="close"
        >
          Cancel
        </button>
        <button
          type="button"
          class="mn-btn mn-btn--primary"
          data-test="column-chooser-save"
          @click="save"
        >
          Save
        </button>
      </footer>
    </dialog>
  </div>
</template>
