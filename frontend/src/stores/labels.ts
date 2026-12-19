import { ref } from 'vue'
import { defineStore } from 'pinia'

import { createLabel, deleteLabel, listLabels, updateLabelColor } from '@/api/recurring'

import type { Label, LabelWithUsage } from '@/api/types'

/**
 * Label select source. `ensure(name)` find-or-creates case-insensitively so a
 * free-text label from a form always resolves to a stable id. Also backs the
 * Settings label manager: list (`load`), recolor (`updateColor`), and delete
 * (`remove`, blocked server-side for labels still in use).
 */
export const useLabelsStore = defineStore('labels', () => {
  const labels = ref<LabelWithUsage[]>([])

  let request = 0
  const loaded = ref(false)

  async function load(): Promise<void> {
    const current = ++request
    const rows = await listLabels()
    if (current !== request) return
    labels.value = rows
    loaded.value = true
  }

  async function ensure(name: string, color?: string): Promise<Label> {
    const existing = labels.value.find(
      (l) => l.name.toLowerCase() === name.toLowerCase(),
    )
    if (existing) {
      return existing
    }
    const created = await createLabel(name, color)
    await load()
    return created
  }

  async function updateColor(id: number, color: string): Promise<void> {
    await updateLabelColor(id, color)
    await load()
  }

  async function remove(id: number): Promise<void> {
    await deleteLabel(id)
    await load()
  }

  return { labels, loaded, load, ensure, updateColor, remove }
})
