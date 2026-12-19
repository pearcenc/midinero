import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { effectScope } from 'vue'
import { createPinia, setActivePinia } from 'pinia'

import { deleteGridLayout, listGridLayouts, saveGridLayout } from '@/api/gridLayouts'
import { useGridColumns } from '@/components/grid/useGridColumns'
import { useDataSyncStore, useServerRefresh } from '@/stores/dataSync'
import { useGridLayoutsStore } from '@/stores/gridLayouts'
import type { GridColumnDef } from '@/utils/gridColumns'

vi.mock('@/api/gridLayouts', () => ({
  listGridLayouts: vi.fn(),
  saveGridLayout: vi.fn(),
  deleteGridLayout: vi.fn(),
}))

const saved = (layout: object) => ({
  order: [],
  hidden: [],
  widths: {},
  updated_at: '2026-11-03T00:00:00Z',
  ...layout,
})

describe('grid layouts store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetAllMocks()
  })

  it('loads the open file’s layouts', async () => {
    vi.mocked(listGridLayouts).mockResolvedValue({
      layouts: { bills: saved({ hidden: ['type'] }) },
    })
    const store = useGridLayoutsStore()
    await store.load()
    expect(store.loaded).toBe(true)
    expect(store.layouts).toEqual({
      bills: { order: [], hidden: ['type'], widths: {} },
    })
  })

  it('keeps every grid at its defaults when loading fails', async () => {
    vi.mocked(listGridLayouts).mockRejectedValue(new Error('offline'))
    const store = useGridLayoutsStore()
    await store.load()
    expect(store.layouts).toEqual({})
    expect(store.error).toBe('offline')
  })

  it('shows a save at once and then the server’s normalized copy', async () => {
    let resolve!: (value: ReturnType<typeof saved>) => void
    vi.mocked(saveGridLayout).mockReturnValue(new Promise((r) => (resolve = r)))
    const store = useGridLayoutsStore()
    const pending = store.save('ledger', { widths: { payee: 300.4 } })
    expect(store.layouts.ledger).toEqual({ widths: { payee: 300.4 } })
    resolve(saved({ widths: { payee: 300 } }))
    await pending
    expect(store.layouts.ledger).toEqual({
      order: [],
      hidden: [],
      widths: { payee: 300 },
    })
  })

  it('never lets an older reply overwrite a newer save', async () => {
    const replies: Array<(value: ReturnType<typeof saved>) => void> = []
    vi.mocked(saveGridLayout).mockImplementation(
      () => new Promise((r) => replies.push(r)),
    )
    const store = useGridLayoutsStore()
    const first = store.save('ledger', { hidden: ['check'] })
    const second = store.save('ledger', { hidden: ['memo'] })
    replies[1](saved({ hidden: ['memo'] }))
    replies[0](saved({ hidden: ['check'] }))
    await Promise.all([first, second])
    expect(store.layouts.ledger?.hidden).toEqual(['memo'])
  })

  it('preserves a reset and pending save across a passive read, and ignores older reads', async () => {
    const replies: Array<(value: Awaited<ReturnType<typeof listGridLayouts>>) => void> =
      []
    vi.mocked(listGridLayouts).mockImplementation(
      () => new Promise((resolve) => replies.push(resolve)),
    )
    let confirmSave!: (value: ReturnType<typeof saved>) => void
    vi.mocked(saveGridLayout).mockImplementation(
      () =>
        new Promise((resolve) => {
          confirmSave = resolve
        }),
    )
    vi.mocked(deleteGridLayout).mockResolvedValue(undefined)
    const store = useGridLayoutsStore()
    const old = store.load()
    const saving = store.save('ledger', { hidden: ['memo'] })
    const passive = store.load()
    await store.reset('forecast')
    replies[1]({
      layouts: {
        ledger: saved({ hidden: ['check'] }),
        forecast: saved({ hidden: ['date'] }),
      },
    })
    await passive
    expect(store.layouts.ledger?.hidden).toEqual(['memo'])
    expect(store.layouts.forecast).toBeUndefined()
    replies[0]({ layouts: { bills: saved({ hidden: ['amount'] }) } })
    await old
    expect(store.layouts.bills).toBeUndefined()
    confirmSave(saved({ hidden: ['memo'] }))
    await saving
  })

  it('reconciles an initial layout read if the first revision arrived before the App watcher', async () => {
    const replies: Array<(value: Awaited<ReturnType<typeof listGridLayouts>>) => void> =
      []
    vi.mocked(listGridLayouts).mockImplementation(
      () => new Promise((resolve) => replies.push(resolve)),
    )
    const sync = useDataSyncStore()
    const store = useGridLayoutsStore()
    const firstRead = store.load()
    sync.receive(`${'a'.repeat(32)}/6/0`)
    replies[0]({ layouts: { ledger: saved({ hidden: ['check'] }) } })
    await firstRead

    const scope = effectScope()
    scope.run(() =>
      useServerRefresh(
        () => store.load(),
        'database',
        () => store.writing,
        store.readRevision,
      ),
    )
    expect(replies).toHaveLength(2)
    replies[1]({ layouts: { ledger: saved({ hidden: ['memo'] }) } })
    await flushPromises()
    expect(store.layouts.ledger?.hidden).toEqual(['memo'])
    expect(store.readRevision).toBe(sync.database)
    scope.stop()
  })

  it('reset forgets the grid’s layout', async () => {
    vi.mocked(listGridLayouts).mockResolvedValue({
      layouts: { forecast: saved({ hidden: ['account'] }) },
    })
    vi.mocked(deleteGridLayout).mockResolvedValue(undefined)
    const store = useGridLayoutsStore()
    await store.load()
    await store.reset('forecast')
    expect(store.layouts.forecast).toBeUndefined()
    expect(deleteGridLayout).toHaveBeenCalledWith('forecast')
  })
})

describe('a saved layout applied to a grid', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  const COLUMNS: GridColumnDef[] = [
    { id: 'date', label: 'Date', width: 80, minWidth: 60 },
    { id: 'payee', label: 'Payee', width: 160, minWidth: 80, flex: 1 },
    { id: 'memo', label: 'Memo', width: 120, minWidth: 60 },
    { id: 'amount', label: 'Amount', width: 100, minWidth: 60 },
  ]

  it('drops a removed column and shows a new one in its default place', () => {
    const store = useGridLayoutsStore()
    // Saved before `memo` existed, and while a `check` column still did.
    store.layouts = {
      ledger: { order: ['amount', 'check', 'date', 'payee'], hidden: ['check'] },
    }
    const grid = useGridColumns('ledger', COLUMNS, { gap: 0, padding: 0 })
    expect(grid.columns.value.map((c) => c.id)).toEqual([
      'amount',
      'date',
      'payee',
      'memo',
    ])
  })

  it('follows the store when another file’s layouts load', () => {
    const store = useGridLayoutsStore()
    const grid = useGridColumns('ledger', COLUMNS, { gap: 0, padding: 0 })
    expect(grid.tracks.value).toBe('80px minmax(160px, 1fr) 120px 100px 36px')
    store.layouts = { ledger: { hidden: ['memo'], widths: { payee: 200 } } }
    expect(grid.tracks.value).toBe('80px 200px 100px 36px')
  })
})
