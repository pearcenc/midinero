import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { getApplicationSettings, updateApplicationSettings } from '@/api/settings'
import { usePrivacyStore } from '@/stores/privacy'

vi.mock('@/api/settings', () => ({
  getApplicationSettings: vi.fn(),
  updateApplicationSettings: vi.fn(),
}))

describe('in-memory privacy store (#0424)', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    localStorage.clear()
    setActivePinia(createPinia())
  })

  it('starts unmasked and ignores the retired browser-local value', () => {
    localStorage.setItem('midinero.maskAmounts', 'true')
    expect(usePrivacyStore().maskEnabled).toBe(false)
  })

  it('toggles without any API request or browser storage', () => {
    const store = usePrivacyStore()
    store.toggleMask()
    expect(store.maskEnabled).toBe(true)
    store.toggleMask()
    expect(store.maskEnabled).toBe(false)
    store.setMask(true)
    expect(store.maskEnabled).toBe(true)
    expect(updateApplicationSettings).not.toHaveBeenCalled()
    expect(getApplicationSettings).not.toHaveBeenCalled()
    expect(localStorage.length).toBe(0)
  })

  it('keeps the mask for the life of the store and starts unmasked in a new one', () => {
    usePrivacyStore().setMask(true)
    expect(usePrivacyStore().maskEnabled).toBe(true)
    // A reload or relaunch builds a fresh Pinia.
    setActivePinia(createPinia())
    expect(usePrivacyStore().maskEnabled).toBe(false)
  })
})
