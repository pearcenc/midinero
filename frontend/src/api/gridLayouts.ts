import { jsonInit, request } from './client'

import type { GridId } from '@/components/grid/useGridColumns'
import type { GridLayout } from '@/utils/gridColumns'

/** A layout as the server stored it: normalized, widths clamped (#0437). */
export interface SavedGridLayout {
  order: string[]
  hidden: string[]
  widths: Record<string, number>
  updated_at: string
}

/** Every saved layout in the open database file, keyed by grid id. */
export function listGridLayouts(): Promise<{
  layouts: Record<string, SavedGridLayout>
}> {
  return request('/api/settings/grid-layouts')
}

/** Replace one grid's layout. */
export function saveGridLayout(
  id: GridId,
  layout: GridLayout,
): Promise<SavedGridLayout> {
  return request(
    `/api/settings/grid-layouts/${id}`,
    jsonInit('PUT', {
      order: layout.order ?? [],
      hidden: layout.hidden ?? [],
      widths: layout.widths ?? {},
    }),
  )
}

/** Forget one grid's layout, so it returns to its defaults. */
export function deleteGridLayout(id: GridId): Promise<void> {
  return request(`/api/settings/grid-layouts/${id}`, { method: 'DELETE' })
}
