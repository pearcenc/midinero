import { ref } from 'vue'
import { defineStore } from 'pinia'

import {
  createRecurring,
  deleteRecurring,
  enterRecurring,
  listRecurring,
  skipRecurring,
  updateRecurring,
} from '@/api/recurring'

import type { RecurringGridRow } from '@/api/types'
import type {
  RecurringEnterPayload,
  RecurringPayload,
  RecurringSkipMode,
} from '@/api/recurring'

/**
 * Single source of truth for the Bills grid rows (one per active series).
 * The server remains authoritative: every mutation re-fetches the full list.
 */
export const useRecurringStore = defineStore('recurring', () => {
  const items = ref<RecurringGridRow[]>([])

  let request = 0

  async function load(): Promise<void> {
    const current = ++request
    const rows = await listRecurring()
    if (current !== request) return
    items.value = rows
  }

  async function add(payload: RecurringPayload): Promise<RecurringGridRow> {
    const created = await createRecurring(payload)
    await load()
    return created
  }

  async function update(
    id: number,
    payload: Partial<RecurringPayload> & { active?: boolean },
  ): Promise<RecurringGridRow> {
    const updated = await updateRecurring(id, payload)
    await load()
    return updated
  }

  async function remove(id: number): Promise<void> {
    await deleteRecurring(id)
    await load()
  }

  async function skip(id: number, mode: RecurringSkipMode): Promise<void> {
    await skipRecurring(id, mode)
    await load()
  }

  async function enter(id: number, payload: RecurringEnterPayload): Promise<void> {
    await enterRecurring(id, payload)
    await load()
  }

  return { items, load, add, update, remove, skip, enter }
})
