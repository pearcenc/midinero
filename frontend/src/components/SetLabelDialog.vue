<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Plus } from '@lucide/vue'

import LabelPill from '@/components/LabelPill.vue'
import { useLabelsStore } from '@/stores/labels'

/**
 * Bulk Set label modal (#0304): one label, or none, for every selected entry.
 * `current` is the selection's shared label (null when all are unlabelled) or
 * undefined when the selection is mixed, which pre-selects nothing. A new label
 * typed into the create row is find-or-created and becomes the choice.
 */
const props = withDefaults(
  defineProps<{
    count: number
    current: number | null | undefined
    loading?: boolean
    saving?: boolean
  }>(),
  { loading: false, saving: false },
)

const emit = defineEmits<{
  (e: 'confirm', labelId: number | null): void
  (e: 'cancel'): void
}>()

const store = useLabelsStore()
const orderedLabels = computed(() =>
  [...store.labels].sort(
    (left, right) =>
      right.usage - left.usage ||
      left.name.localeCompare(right.name) ||
      left.id - right.id,
  ),
)

// The chosen label id, null for "no label", or undefined while nothing is chosen.
const draft = ref<number | null | undefined>(props.current)
watch(
  () => props.current,
  (current) => {
    draft.value = current
  },
)

const changed = computed(
  () => draft.value !== undefined && draft.value !== props.current,
)

const newName = ref('')
const creating = ref(false)
const createError = ref<string | null>(null)

async function createLabel(): Promise<void> {
  const name = newName.value.trim()
  if (!name || creating.value) return
  creating.value = true
  createError.value = null
  try {
    draft.value = (await store.ensure(name)).id
    newName.value = ''
  } catch (err) {
    createError.value = err instanceof Error ? err.message : String(err)
  } finally {
    creating.value = false
  }
}

function confirm(): void {
  if (draft.value === undefined) return
  emit('confirm', draft.value)
}
</script>

<template>
  <div class="modal-backdrop" data-test="label-modal" role="dialog" aria-modal="true">
    <div class="label-modal">
      <h2>
        Set label for {{ props.count }}
        {{ props.count === 1 ? 'transaction' : 'transactions' }}
      </h2>
      <div class="label-modal-body">
        <p v-if="props.loading" class="hint" data-test="label-modal-loading">
          Reading selected transactions…
        </p>
        <p
          v-else-if="props.current === undefined"
          class="hint"
          data-test="label-modal-mixed"
        >
          The selected transactions have mixed labels.
        </p>
        <label class="label-choice" data-test="label-choice-none">
          <input
            v-model="draft"
            type="radio"
            name="bulk-label"
            :value="null"
            :disabled="props.loading"
          />
          <span>[No Label]</span>
        </label>
        <label
          v-for="label in orderedLabels"
          :key="label.id"
          class="label-choice"
          :data-test="`label-choice-${label.id}`"
        >
          <input
            v-model="draft"
            type="radio"
            name="bulk-label"
            :value="label.id"
            :disabled="props.loading"
          />
          <LabelPill :name="label.name" :color="label.color" />
        </label>
      </div>
      <form
        class="label-create"
        data-test="label-create-form"
        @submit.prevent="createLabel"
      >
        <input
          v-model="newName"
          class="mn-input"
          data-test="label-create-name"
          placeholder="New label"
          aria-label="New label name"
          :disabled="props.loading || creating"
        />
        <button
          type="submit"
          class="mn-btn mn-btn--ghost"
          data-test="label-create-add"
          :disabled="props.loading || creating || !newName.trim()"
        >
          <Plus :size="14" aria-hidden="true" />
          Add
        </button>
      </form>
      <p
        v-if="createError"
        class="create-error"
        role="alert"
        data-test="label-create-error"
      >
        {{ createError }}
      </p>
      <footer class="label-modal-actions">
        <button
          type="button"
          class="mn-btn mn-btn--ghost"
          data-test="cancel-label"
          @click="emit('cancel')"
        >
          Cancel
        </button>
        <button
          type="button"
          class="mn-btn mn-btn--primary"
          data-test="confirm-label"
          :disabled="props.saving || props.loading || !changed"
          @click="confirm"
        >
          Confirm
        </button>
      </footer>
    </div>
  </div>
</template>

<style scoped>
.modal-backdrop {
  position: fixed;
  inset: 0;
  z-index: 20;
  display: grid;
  place-items: center;
  background: rgb(0 0 0 / 45%);
}
.label-modal {
  display: flex;
  flex-direction: column;
  min-width: 360px;
  max-height: 70vh;
  padding: 20px;
  box-sizing: border-box;
  overflow: hidden;
  border-radius: var(--radius-md);
  background: var(--color-surface);
}
.label-modal h2 {
  flex: none;
}
.label-modal-body {
  min-height: 0;
  overflow-y: auto;
}
.hint {
  margin: 0 0 8px;
  color: var(--color-text-muted);
  font-size: 13px;
}
.label-choice {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 0;
  cursor: pointer;
}
.label-create {
  display: flex;
  flex: none;
  gap: 8px;
  padding-top: 12px;
  border-top: 1px solid var(--color-border);
}
.label-create input {
  flex: 1;
}
.create-error {
  flex: none;
  margin: 8px 0 0;
  color: var(--color-danger);
  font-size: 13px;
}
.label-modal-actions {
  display: flex;
  flex: none;
  justify-content: flex-end;
  gap: 8px;
  padding-top: 12px;
  border-top: 1px solid var(--color-border);
}
</style>
