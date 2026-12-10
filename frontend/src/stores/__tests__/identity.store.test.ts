import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { getIdentity } from '@/api/identity'
import { useIdentityStore } from '@/stores/identity'

vi.mock('@/api/identity', () => ({ getIdentity: vi.fn() }))

describe('identity store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.mocked(getIdentity).mockReset()
  })

  it('starts as Anon Admin before the call resolves', () => {
    const store = useIdentityStore()
    expect(store.displayName).toBe('Anon Admin')
    expect(store.canWrite).toBe(true)
    expect(store.asserted).toBe(false)
    expect(store.resolved).toBe(false)
  })

  it('exposes an Admin identity as writable', async () => {
    vi.mocked(getIdentity).mockResolvedValue({
      display_name: 'The Boss',
      role: 'Admin',
      asserted: true,
    })
    const store = useIdentityStore()
    await store.load()

    expect(store.displayName).toBe('The Boss')
    expect(store.canWrite).toBe(true)
    expect(store.asserted).toBe(true)
    expect(store.resolved).toBe(true)
  })

  it('exposes a ReadOnly identity as not writable', async () => {
    vi.mocked(getIdentity).mockResolvedValue({
      display_name: 'Guest Person',
      role: 'ReadOnly',
      asserted: true,
    })
    const store = useIdentityStore()
    await store.load()

    expect(store.displayName).toBe('Guest Person')
    expect(store.canWrite).toBe(false)
  })

  it('keeps the anonymous fallback when no identity was asserted', async () => {
    vi.mocked(getIdentity).mockResolvedValue({
      display_name: 'Anon Admin',
      role: 'Admin',
      asserted: false,
    })
    const store = useIdentityStore()
    await store.load()

    expect(store.displayName).toBe('Anon Admin')
    expect(store.canWrite).toBe(true)
    expect(store.asserted).toBe(false)
  })

  it('degrades a failed fetch to an unproxied local run, not a lockout', async () => {
    vi.mocked(getIdentity).mockRejectedValue(new Error('network down'))
    const store = useIdentityStore()
    await expect(store.load()).resolves.toBeUndefined()

    expect(store.displayName).toBe('Anon Admin')
    expect(store.canWrite).toBe(true)
    expect(store.asserted).toBe(false)
    expect(store.resolved).toBe(true)
  })

  it('takes an unasserted ReadOnly answer from the server, not its own default', async () => {
    // MIDINERO_IDENTITY_ANONYMOUS_ROLE=ReadOnly (#0193): the request asserted no
    // identity and is still read-only. The client owns the fallback, never the
    // rule, so it must not "correct" this back to Admin.
    vi.mocked(getIdentity).mockResolvedValue({
      display_name: 'Anon ReadOnly',
      role: 'ReadOnly',
      asserted: false,
    })
    const store = useIdentityStore()
    await store.load()

    expect(store.displayName).toBe('Anon ReadOnly')
    expect(store.canWrite).toBe(false)
    expect(store.asserted).toBe(false)
  })

  it('recovers a ReadOnly role from a stale Admin default', async () => {
    const store = useIdentityStore()
    vi.mocked(getIdentity).mockResolvedValue({
      display_name: 'Guest',
      role: 'ReadOnly',
      asserted: true,
    })
    await store.load()
    expect(store.canWrite).toBe(false)
  })
})
