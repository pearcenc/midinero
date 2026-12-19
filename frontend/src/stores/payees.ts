import { ref } from 'vue'
import { defineStore } from 'pinia'

import { createPayee, listPayees } from '@/api/recurring'

import type { Payee } from '@/api/types'

/**
 * Payee autocomplete source. `ensure(name)` find-or-creates case-insensitively
 * so a free-text payee from a form always resolves to a stable id.
 */
export const usePayeesStore = defineStore('payees', () => {
  const payees = ref<Payee[]>([])

  let request = 0
  const loaded = ref(false)

  async function load(): Promise<void> {
    const current = ++request
    const rows = await listPayees()
    if (current !== request) return
    payees.value = rows
    loaded.value = true
  }

  async function ensure(name: string): Promise<Payee> {
    const existing = payees.value.find(
      (p) => p.name.toLowerCase() === name.toLowerCase(),
    )
    if (existing) {
      return existing
    }
    const created = await createPayee(name)
    await load()
    return created
  }

  return { payees, loaded, load, ensure }
})
