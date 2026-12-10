import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { useAccountsStore } from '@/stores/accounts'
import {
  createAccount,
  deleteAccount,
  listAccounts,
  updateAccount,
} from '@/api/accounts'

vi.mock('@/api/accounts', () => ({
  listAccounts: vi.fn(),
  createAccount: vi.fn(),
  updateAccount: vi.fn(),
  deleteAccount: vi.fn(),
}))

describe('accounts store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetAllMocks()
  })

  it('load() replaces the reactive accounts list', async () => {
    vi.mocked(listAccounts).mockResolvedValue([{ id: 1, name: 'Checking' }] as never)
    const store = useAccountsStore()

    expect(store.accounts).toEqual([])
    await store.load()

    expect(store.accounts).toHaveLength(1)
    expect(store.accounts[0].name).toBe('Checking')
  })

  it('add() persists the account then reloads the list', async () => {
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    vi.mocked(createAccount).mockResolvedValue({ id: 7, name: 'New' } as never)
    const store = useAccountsStore()

    const created = await store.add({ name: 'New', kind: 'checking' })

    expect(createAccount).toHaveBeenCalledWith({ name: 'New', kind: 'checking' })
    expect(created.id).toBe(7)
    expect(listAccounts).toHaveBeenCalledTimes(1)
  })

  it('update() persists the mutation then reloads the list', async () => {
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    vi.mocked(updateAccount).mockResolvedValue({} as never)
    const store = useAccountsStore()

    await store.update(1, { opening_balance: '9.00' })

    expect(updateAccount).toHaveBeenCalledWith(1, { opening_balance: '9.00' })
    expect(listAccounts).toHaveBeenCalled()
  })

  it('remove() persists the deletion then reloads the list', async () => {
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    vi.mocked(deleteAccount).mockResolvedValue(undefined)
    const store = useAccountsStore()

    await store.remove(1)

    expect(deleteAccount).toHaveBeenCalledWith(1)
    expect(listAccounts).toHaveBeenCalled()
  })

  it('byId() resolves an account from the loaded list', async () => {
    vi.mocked(listAccounts).mockResolvedValue([
      { id: 1, name: 'A' },
      { id: 2, name: 'B' },
    ] as never)
    const store = useAccountsStore()

    await store.load()

    expect(store.byId(2)?.name).toBe('B')
    expect(store.byId(99)).toBeUndefined()
  })
})
