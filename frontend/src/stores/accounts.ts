import { ref } from 'vue'
import { defineStore } from 'pinia'

import {
  createAccount,
  deleteAccount,
  listAccounts,
  updateAccount,
} from '@/api/accounts'

import type { Account, AccountKind } from '@/api/types'

/**
 * Single source of truth for the account list.
 *
 * Every consumer (sidebar, accounts view, import view, ledger view) reads from
 * `accounts` and mutates through the store actions, so a change made in one
 * component propagates automatically. The server remains authoritative: every
 * mutation re-fetches the full list via `load()`, which also picks up
 * server-side drift (e.g. balance changes from an import) and fresh
 * `current_balance` values.
 */
export const useAccountsStore = defineStore('accounts', () => {
  const accounts = ref<Account[]>([])

  let request = 0

  async function load(): Promise<void> {
    const current = ++request
    const rows = await listAccounts()
    if (current !== request) return
    accounts.value = rows
  }

  async function add(payload: {
    name: string
    kind: AccountKind
    institution_name?: string | null
    opening_balance?: string | null
  }): Promise<Account> {
    const created = await createAccount(payload)
    await load()
    return created
  }

  async function update(
    id: number,
    payload: {
      name?: string
      institution_name?: string | null
      opening_balance?: string | null
      statement_close_day?: number | null
      payment_due_day?: number | null
      credit_limit?: string | null
      interest_rate?: string | null
    },
  ): Promise<Account> {
    const updated = await updateAccount(id, payload)
    await load()
    return updated
  }

  async function remove(id: number): Promise<void> {
    await deleteAccount(id)
    await load()
  }

  function byId(id: number): Account | undefined {
    return accounts.value.find((a) => a.id === id)
  }

  return { accounts, load, add, update, remove, byId }
})
