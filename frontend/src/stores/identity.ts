import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import { getIdentity } from '@/api/identity'

import type { Role } from '@/api/types'

/**
 * Who is looking, and whether they may change anything (feature #0183).
 *
 * Shaped like the `privacy` store — one global value read once and exposed as a
 * flag the rest of the app consults while rendering — both values come from
 * the server, but the client never writes identity.
 *
 * Components ask `canWrite`, never a role string: the question a control has is
 * "may this user change things?", and keeping that the only question is what
 * stops role comparisons spreading through the views.
 *
 * **The fallback is a fallback, not the rule.** Before the call resolves, and if
 * it fails outright, the store reports `Anon Admin` with `canWrite = true`. That
 * is the shipped default for a request with no identity, but the server owns the
 * decision — `MIDINERO_IDENTITY_ANONYMOUS_ROLE` can make an anonymous request
 * `Anon ReadOnly` (#0193), and the store learns that from the response like any
 * other role. The client never assumes it. What the client does guarantee is
 * that a *failed* call does not lock the sole user out of their own app: that
 * path stays Admin, deliberately, and is not surfaced as an error banner.
 */
const FALLBACK_DISPLAY_NAME = 'Anon Admin'

export const useIdentityStore = defineStore('identity', () => {
  const displayName = ref(FALLBACK_DISPLAY_NAME)
  const role = ref<Role>('Admin')
  const asserted = ref(false)
  /** True once the server's answer has been applied (or its failure absorbed). */
  const resolved = ref(false)

  /** Whether this user may perform protected financial writes. */
  const canWrite = computed(() => role.value === 'Admin')

  /**
   * Fetch the identity once. Safe to call again (the app start-up path calls it
   * exactly once); a failure leaves the anonymous-Admin fallback in place.
   */
  async function load(): Promise<void> {
    try {
      const identity = await getIdentity()
      displayName.value = identity.display_name
      role.value = identity.role
      asserted.value = identity.asserted
    } catch {
      // Degrade to an unproxied local run rather than to a locked-out one.
      displayName.value = FALLBACK_DISPLAY_NAME
      role.value = 'Admin'
      asserted.value = false
    } finally {
      resolved.value = true
    }
  }

  return { displayName, role, asserted, resolved, canWrite, load }
})
