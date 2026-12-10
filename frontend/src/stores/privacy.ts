import { ref } from 'vue'
import { defineStore } from 'pinia'

/**
 * Display-only masking, held in memory: each launch or reload starts unmasked
 * and nothing is stored (#0424, reversing #0372's stored preference).
 */
export const usePrivacyStore = defineStore('privacy', () => {
  const maskEnabled = ref(false)

  function setMask(enabled: boolean): void {
    maskEnabled.value = enabled
  }

  function toggleMask(): void {
    maskEnabled.value = !maskEnabled.value
  }

  return { maskEnabled, setMask, toggleMask }
})
