<script setup lang="ts">
/**
 * Chat slide-out panel toggle (feature #0054).
 *
 * A button floated right in every content view's title bar. Clicking it flips
 * the global `chat` store's `open` state, sliding the right-side chat panel in
 * or out of the app shell. `aria-pressed` reflects whether the panel is open so
 * the toggle stays useful while the panel is on screen.
 */
import { MessageCircle } from '@lucide/vue'

import { useChatStore } from '@/stores/chat'

const chatStore = useChatStore()

function onToggle(): void {
  chatStore.toggleChat()
}
</script>

<template>
  <button
    class="chat-toggle"
    data-test="chat-toggle"
    title="Open chat"
    :aria-label="chatStore.open ? 'Close chat' : 'Open chat'"
    :aria-pressed="chatStore.open"
    :class="{ active: chatStore.open }"
    @click="onToggle"
  >
    <MessageCircle :size="18" aria-hidden="true" />
  </button>
</template>

<style scoped>
.chat-toggle {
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
.chat-toggle:hover {
  background: var(--color-primary-tint);
  color: var(--color-primary);
}
.chat-toggle.active {
  background: var(--color-primary-tint);
  color: var(--color-primary);
  border-color: var(--color-accent);
}
</style>
