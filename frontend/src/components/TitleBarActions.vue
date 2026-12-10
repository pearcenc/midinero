<script setup lang="ts">
/**
 * The right-hand end of every view's title bar (feature #0183, story #0187).
 *
 * Two elements that must always appear together, in this order: the requester's
 * display name, then the chat toggle. Every view used to drop in a bare
 * `<ChatToggle />`; composing both here means a new view gets the pair — in the
 * right order — for free, instead of the eleventh view getting it wrong.
 *
 * The name is plain text and deliberately *not* masked by the privacy toggle,
 * which governs monetary amounts only. When no identity was asserted it names
 * the anonymous role the server resolved — `Anon Admin`, the ordinary local
 * case, or `Anon ReadOnly` where the deployment configured that (#0193).
 *
 * The read-only badge is what keeps a missing New Account button from being
 * mysterious: it says which mode the app is in, once, near the identity it
 * belongs to, rather than repeating an explanation beside every hidden control.
 *
 * This block is required on *every* view — including the two that had no
 * title-bar actions before and so gained a chat toggle with it. See
 * docs/architecture.md § UI foundation ("Title-bar actions are composed, not
 * repeated") for why that is the requirement rather than a convention (#0192).
 */
import ChatToggle from '@/components/ChatToggle.vue'
import { useIdentityStore } from '@/stores/identity'

const identity = useIdentityStore()
</script>

<template>
  <div class="title-bar-actions">
    <span
      v-if="!identity.canWrite"
      class="read-only-badge"
      data-test="read-only-badge"
      title="You are signed in to a read-only view. Financial records and scheduled bills or deposits cannot be changed."
      >Read only</span
    >
    <span
      class="identity-name"
      data-test="identity-name"
      :title="identity.displayName"
      >{{ identity.displayName }}</span
    >
    <ChatToggle />
  </div>
</template>

<style scoped>
.title-bar-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}
/* Subordinate to the page title: smaller, muted, and the only element allowed
   to shrink, so a long name truncates instead of pushing the toggle off screen
   or growing the shared 45px title-bar height. */
.identity-name {
  font-size: 12px;
  color: var(--color-text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
  max-width: 22ch;
}
.read-only-badge {
  flex-shrink: 0;
  font-size: 11px;
  line-height: 1;
  padding: 4px 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  color: var(--color-text-muted);
  text-transform: uppercase;
  letter-spacing: 0.04em;
  white-space: nowrap;
}
</style>
