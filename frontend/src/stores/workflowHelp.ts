import { defineStore } from 'pinia'
import { ref } from 'vue'
import { jsonInit, request } from '@/api/client'
import type { HelpTopic } from '@/utils/workflowHelp'

type Preferences = { dismissed: HelpTopic[] }
export const useWorkflowHelpStore = defineStore('workflowHelp', () => {
  const dismissed = ref<HelpTopic[]>([])
  const loaded = ref(false)
  const saving = ref(false)
  const error = ref<string | null>(null)
  let pending: Promise<boolean> | null = null

  async function load(force = false): Promise<boolean> {
    if (loaded.value && !force) return true
    if (pending) return pending
    pending = (async () => {
      try {
        dismissed.value = (await request<Preferences>('/api/settings/help')).dismissed
        loaded.value = true
        error.value = null
        return true
      } catch {
        error.value =
          'Could not load saved help preferences. Help is available on demand.'
        return false
      } finally {
        pending = null
      }
    })()
    return pending
  }
  async function dismiss(topic: HelpTopic): Promise<boolean> {
    if (saving.value) return false
    saving.value = true
    error.value = null
    try {
      if (pending) await pending
      dismissed.value = (
        await request<Preferences>(
          `/api/settings/help/${topic}/dismiss`,
          jsonInit('POST', {}),
        )
      ).dismissed
      loaded.value = true
      return true
    } catch {
      error.value = 'Could not save this dismissal. Please try again.'
      return false
    } finally {
      saving.value = false
    }
  }
  return { dismissed, loaded, saving, error, load, dismiss }
})
