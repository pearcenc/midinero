import { defineStore } from 'pinia'
import { ref } from 'vue'

import {
  deleteGridLayout,
  listGridLayouts,
  saveGridLayout,
  type SavedGridLayout,
} from '@/api/gridLayouts'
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
  const error = ref<string | null>(null)
  // Only the newest write per grid may land its response, so a slow reply to
  // an older write cannot undo a newer one.
  const latest = new Map<GridId, number>()
  let sequence = 0

  function strip(saved: SavedGridLayout): GridLayout {
    return { order: saved.order, hidden: saved.hidden, widths: saved.widths }
  }

  async function load(): Promise<void> {
    try {
      const body = await listGridLayouts()
      const next: Partial<Record<GridId, GridLayout>> = {}
      for (const [id, saved] of Object.entries(body.layouts)) {
        next[id as GridId] = strip(saved)
      }
      layouts.value = next
      loaded.value = true
      error.value = null
    } catch (err) {
      // Every grid still works at its defaults.
      error.value = err instanceof Error ? err.message : String(err)
    }
  }

  async function save(id: GridId, layout: GridLayout): Promise<void> {
    layouts.value = { ...layouts.value, [id]: layout }
    const mine = ++sequence
    latest.set(id, mine)
    try {
      const saved = await saveGridLayout(id, layout)
      if (latest.get(id) === mine) {
        layouts.value = { ...layouts.value, [id]: strip(saved) }
      }
      error.value = null
    } catch (err) {
      error.value = err instanceof Error ? err.message : String(err)
    }
  }

  async function reset(id: GridId): Promise<void> {
    const next = { ...layouts.value }
    delete next[id]
    layouts.value = next
    latest.set(id, ++sequence)
    try {
      await deleteGridLayout(id)
      error.value = null
    } catch (err) {
      error.value = err instanceof Error ? err.message : String(err)
    }
  }

  return { layouts, loaded, error, load, save, reset }
})
