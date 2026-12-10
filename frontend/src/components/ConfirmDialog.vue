<script setup lang="ts">
/**
 * Minimal modal confirmation. Used for destructive grid actions (delete) where
 * the operator must confirm before the mutation fires.
 */
defineProps<{
  open: boolean
  title: string
  message: string
  confirmLabel?: string
}>()

const emit = defineEmits<{
  (e: 'update:open', open: boolean): void
  (e: 'confirm'): void
}>()
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="mn-overlay"
      data-test="confirm-dialog"
      @mousedown.self="emit('update:open', false)"
    >
      <div class="mn-dialog mn-dialog--sm">
        <h2 class="mn-section-title">{{ title }}</h2>
        <p class="mn-dialog-body" data-test="confirm-message">{{ message }}</p>
        <footer class="mn-dialog-actions">
          <button
            type="button"
            class="mn-btn"
            data-test="confirm-cancel"
            @click="emit('update:open', false)"
          >
            Cancel
          </button>
          <button
            type="button"
            class="mn-btn mn-btn--danger-solid"
            data-test="confirm-ok"
            @click="emit('confirm')"
          >
            {{ confirmLabel ?? 'Confirm' }}
          </button>
        </footer>
      </div>
    </div>
  </Teleport>
</template>
