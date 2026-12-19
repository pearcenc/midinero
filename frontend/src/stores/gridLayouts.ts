import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import {
  deleteGridLayout,
  listGridLayouts,
  saveGridLayout,
  type SavedGridLayout,
} from '@/api/gridLayouts'
import { useDataSyncStore } from '@/stores/dataSync'
import type { GridId } from '@/components/grid/useGridColumns'
import type { GridLayout } from '@/utils/gridColumns'

/**
 * The open database file's saved grid layouts (#0437). Loaded once when the
 * app starts; a desktop file switch reloads the window, so the new file's
 * layouts are loaded the same way. A grid with no entry uses its defaults.
 */
export const useGridLayoutsStore = defineStore('gridLayouts', () => {
  const layouts = ref<Partial<Record<GridId, GridLayout>>>({})
  const loaded = ref(false)
  const readRevision = ref(-1)
  const error = ref<string | null>(null)
  // Only the newest write per grid may land its response, so a slow reply to
  // an older write cannot undo a newer one.
  const latest = new Map<GridId, number>()
  let sequence = 0
  let loadSequence = 0
  const writes = ref(new Map<GridId, number>())
  const writing = computed(() => writes.value.size > 0)

  function strip(saved: SavedGridLayout): GridLayout {
    return { order: saved.order, hidden: saved.hidden, widths: saved.widths }
  }

  async function load(): Promise<boolean> {
    const revision = useDataSyncStore().database
    const request = ++loadSequence
    const startedAt = sequence
    const pending = new Set(writes.value.keys())
    try {
      const body = await listGridLayouts()
      if (request !== loadSequence) return false
      const next: Partial<Record<GridId, GridLayout>> = {}
      const ids = new Set([
        ...Object.keys(body.layouts),
        ...Object.keys(layouts.value),
      ] as GridId[])
      for (const id of ids) {
        if (pending.has(id) || (latest.get(id) ?? 0) > startedAt) {
          const current = layouts.value[id]
          if (current) next[id] = current
        } else {
          const saved = body.layouts[id]
          if (saved) next[id] = strip(saved)
        }
      }
      layouts.value = next
      loaded.value = true
      readRevision.value = revision
      error.value = null
      return true
    } catch (err) {
      // Every grid still works at its defaults.
      if (request === loadSequence)
        error.value = err instanceof Error ? err.message : String(err)
      return false
    }
  }

  function beginWrite(id: GridId): number {
    const mine = ++sequence
    latest.set(id, mine)
    writes.value.set(id, (writes.value.get(id) ?? 0) + 1)
    return mine
  }

  function finishWrite(id: GridId): void {
    const remaining = (writes.value.get(id) ?? 1) - 1
    if (remaining) writes.value.set(id, remaining)
    else writes.value.delete(id)
  }

  async function save(id: GridId, layout: GridLayout): Promise<void> {
    layouts.value = { ...layouts.value, [id]: layout }
    const mine = beginWrite(id)
    try {
      const saved = await saveGridLayout(id, layout)
      if (latest.get(id) === mine) {
        layouts.value = { ...layouts.value, [id]: strip(saved) }
      }
      error.value = null
    } catch (err) {
      error.value = err instanceof Error ? err.message : String(err)
    } finally {
      finishWrite(id)
    }
  }

  async function reset(id: GridId): Promise<void> {
    const next = { ...layouts.value }
    delete next[id]
    layouts.value = next
    beginWrite(id)
    try {
      await deleteGridLayout(id)
      error.value = null
    } catch (err) {
      error.value = err instanceof Error ? err.message : String(err)
    } finally {
      finishWrite(id)
    }
  }

  return { layouts, loaded, readRevision, error, writing, load, save, reset }
})
