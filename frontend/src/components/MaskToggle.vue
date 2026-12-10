<script setup lang="ts">
/**
 * Privacy "hide amounts" toggle.
 *
 * A button floated to the right of the "midinero" title in the sidebar top.
 * Clicking it flips the global `privacy` store's `maskEnabled` state, which
 * redacts every monetary amount on screen (digits -> `X`, preserving
 * sign/symbol/grouping/cents) via the shared `formatMoney` funnel. `aria-pressed`
 * and a dynamic label/title reflect whether amounts are currently hidden. The
 * state lives only in memory; a reload starts unmasked (#0424).
 */
import { Eye, EyeOff } from '@lucide/vue'
import { storeToRefs } from 'pinia'

import { usePrivacyStore } from '@/stores/privacy'

const privacyStore = usePrivacyStore()
const { maskEnabled } = storeToRefs(privacyStore)
</script>

<template>
  <button
    type="button"
    class="mask-toggle"
    data-test="mask-toggle"
    :title="maskEnabled ? 'Show amounts' : 'Hide amounts'"
    :aria-label="maskEnabled ? 'Show amounts' : 'Hide amounts'"
    :aria-pressed="maskEnabled"
    :class="{ active: maskEnabled }"
    @click="privacyStore.toggleMask()"
  >
    <EyeOff v-if="maskEnabled" :size="18" aria-hidden="true" />
    <Eye v-else :size="18" aria-hidden="true" />
  </button>
</template>

<style scoped>
.mask-toggle {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 6px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  color: var(--color-text-muted);
  cursor: pointer;
  flex-shrink: 0;
}
.mask-toggle:hover {
  background: var(--color-primary-tint);
  color: var(--color-primary);
}
.mask-toggle.active {
  background: var(--color-primary-tint);
  color: var(--color-primary);
  border-color: var(--color-accent);
}
</style>
