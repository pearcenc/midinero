<script setup lang="ts">
/**
 * One attached file in the chat (#0414): its cleaned name, size and status.
 *
 * In the composer a chip is `uploading`, `ready` or `refused` (with the
 * server's message) and can be removed until the message is sent; on a sent
 * message it is `sent` and stays in the transcript. An OFX/QFX statement offers
 * **Import** (#0417), and a notice says when the active sandbox cannot open the
 * file (Pyvisor, #0420).
 */
import { FileText, Image, LoaderCircle, Paperclip, X } from '@lucide/vue'
import { computed } from 'vue'

export type ChipStatus = 'uploading' | 'ready' | 'refused' | 'sent'

const props = defineProps<{
  name: string
  sizeBytes: number | null
  status: ChipStatus
  mediaType?: string | null
  error?: string | null
  notice?: string | null
  importWarning?: string | null
  importable?: string | null
  removable?: boolean
}>()

const emit = defineEmits<{ remove: []; import: [] }>()

const isImage = computed(() => (props.mediaType ?? '').startsWith('image/'))

const size = computed(() => formatBytes(props.sizeBytes))

function formatBytes(bytes: number | null): string {
  if (bytes == null) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}
</script>

<template>
  <div
    class="upload-chip"
    :class="`upload-chip--${status}`"
    data-test="upload-chip"
    :data-status="status"
  >
    <span class="upload-chip-main">
      <LoaderCircle
        v-if="status === 'uploading'"
        :size="14"
        class="upload-chip-spin"
        aria-hidden="true"
      />
      <Image v-else-if="isImage" :size="14" aria-hidden="true" />
      <FileText v-else-if="status !== 'refused'" :size="14" aria-hidden="true" />
      <Paperclip v-else :size="14" aria-hidden="true" />
      <span class="upload-chip-name" data-test="upload-chip-name" :title="name">{{
        name
      }}</span>
      <span v-if="size" class="upload-chip-size" data-test="upload-chip-size">{{
        size
      }}</span>
      <span v-if="status === 'uploading'" class="upload-chip-state">Uploading…</span>
      <button
        v-if="importable === 'ofx' && status !== 'uploading' && status !== 'refused'"
        type="button"
        class="mn-btn mn-btn--sm"
        data-test="upload-chip-import"
        title="Open this statement in the reviewed import"
        @click="emit('import')"
      >
        Import
      </button>
      <button
        v-if="removable"
        type="button"
        class="upload-chip-remove"
        data-test="upload-chip-remove"
        :aria-label="`Remove ${name}`"
        @click="emit('remove')"
      >
        <X :size="13" aria-hidden="true" />
      </button>
    </span>
    <span
      v-if="status === 'refused'"
      class="upload-chip-error"
      data-test="upload-chip-error"
    >
      {{ error }}
    </span>
    <template v-else>
      <span v-if="notice" class="upload-chip-notice" data-test="upload-chip-notice">
        {{ notice }}
      </span>
      <span
        v-if="importWarning"
        class="upload-chip-error"
        data-test="upload-chip-import-warning"
      >
        {{ importWarning }}
      </span>
    </template>
  </div>
</template>

<style scoped>
.upload-chip {
  display: inline-flex;
  flex-direction: column;
  gap: 2px;
  max-width: 100%;
  padding: 4px 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  font-size: 12px;
}
.upload-chip--refused {
  border-color: var(--color-danger);
}
.upload-chip-main {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.upload-chip-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--color-text);
}
.upload-chip-size,
.upload-chip-state,
.upload-chip-notice {
  color: var(--color-text-muted);
}
.upload-chip-error {
  color: var(--color-danger);
}
.upload-chip-remove {
  display: inline-flex;
  padding: 2px;
  border: 0;
  background: transparent;
  color: var(--color-text-muted);
  cursor: pointer;
}
.upload-chip-spin {
  animation: upload-spin 0.8s linear infinite;
}
@keyframes upload-spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
