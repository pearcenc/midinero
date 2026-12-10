import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import {
  createRecurring,
  deleteRecurring,
  listRecurring,
  skipRecurring,
  updateRecurring,
} from '@/api/recurring'
import { useRecurringStore } from '@/stores/recurring'

vi.mock('@/api/recurring', () => ({
  listRecurring: vi.fn(),
  createRecurring: vi.fn(),
  updateRecurring: vi.fn(),
  deleteRecurring: vi.fn(),
  skipRecurring: vi.fn(),
}))

const row = {
  id: 1,
  kind: 'bill',
  payee: 'Acme',
  payee_id: 1,
  account_id: 1,
  account_name: 'Checking',
  amount: '85.25',
  frequency: 'monthly',
  frequency_label: 'Monthly',
  next_date: '2026-02-15',
  remaining_count: null,
  memo: null,
  active: true,
  due_date: '2026-02-15',
  occurrence_status: 'pending',
  scheduled_amount: '85.25',
  overdue_days: 5,
  liveness: 'active',
}

describe('recurring store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetAllMocks()
  })

  it('load() replaces the rows', async () => {
    vi.mocked(listRecurring).mockResolvedValue([row] as never)
    const store = useRecurringStore()
    expect(store.items).toEqual([])
    await store.load()
    expect(store.items).toHaveLength(1)
    expect(store.items[0].payee).toBe('Acme')
  })

  it('add() persists then reloads the list', async () => {
    vi.mocked(listRecurring).mockResolvedValue([] as never)
    vi.mocked(createRecurring).mockResolvedValue(row as never)
    const store = useRecurringStore()

    await store.add({
      kind: 'bill',
      payee_id: 1,
      account_id: 1,
      amount: '85.25',
      frequency: 'monthly',
      next_date: '2026-02-15',
    })

    expect(createRecurring).toHaveBeenCalledWith({
      kind: 'bill',
      payee_id: 1,
      account_id: 1,
      amount: '85.25',
      frequency: 'monthly',
      next_date: '2026-02-15',
    })
    expect(listRecurring).toHaveBeenCalled()
  })

  it('update() persists the mutation then reloads', async () => {
    vi.mocked(listRecurring).mockResolvedValue([] as never)
    vi.mocked(updateRecurring).mockResolvedValue(row as never)
    const store = useRecurringStore()

    await store.update(1, { amount: '90.00' })

    expect(updateRecurring).toHaveBeenCalledWith(1, { amount: '90.00' })
    expect(listRecurring).toHaveBeenCalled()
  })

  it('remove() persists the deletion then reloads', async () => {
    vi.mocked(listRecurring).mockResolvedValue([] as never)
    vi.mocked(deleteRecurring).mockResolvedValue(undefined)
    const store = useRecurringStore()

    await store.remove(1)

    expect(deleteRecurring).toHaveBeenCalledWith(1)
    expect(listRecurring).toHaveBeenCalled()
  })

  it('skip() persists the skip then reloads', async () => {
    vi.mocked(listRecurring).mockResolvedValue([] as never)
    vi.mocked(skipRecurring).mockResolvedValue(row as never)
    const store = useRecurringStore()

    await store.skip(1, 'overdue')

    expect(skipRecurring).toHaveBeenCalledWith(1, 'overdue')
    expect(listRecurring).toHaveBeenCalled()
  })
})
