<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { X } from '@lucide/vue'

import { useLabelsStore } from '@/stores/labels'

import type { Label } from '@/api/types'

const props = withDefaults(
  defineProps<{
    modelValue: Label | null
    placeholder?: string
  }>(),
  { placeholder: 'No label' },
)

const emit = defineEmits<{ (e: 'update:modelValue', label: Label | null): void }>()

const store = useLabelsStore()
const query = ref('')
const open = ref(false)

// The input shows the chosen label's name; typing filters the options.
watch(
  () => props.modelValue,
  (label) => {
    query.value = label?.name ?? ''
  },
  { immediate: true },
)

onMounted(() => {
  void store.load()
})

const trimmed = computed(() => query.value.trim())

// Unfiltered while the input still shows the current choice.
const filtering = computed(
  () => trimmed.value !== '' && trimmed.value !== props.modelValue?.name,
)

const matches = computed(() => {
  if (!filtering.value) {
    return store.labels
  }
  const t = trimmed.value.toLowerCase()
  return store.labels.filter((label) => label.name.toLowerCase().includes(t))
})

const exactMatch = computed(() =>
  store.labels.find((l) => l.name.toLowerCase() === trimmed.value.toLowerCase()),
)

function select(label: Label | null) {
  emit('update:modelValue', label)
  query.value = label?.name ?? ''
  open.value = false
}

async function createNew() {
  if (!trimmed.value || exactMatch.value) {
    return
  }
  select(await store.ensure(trimmed.value))
}

function close() {
  open.value = false
  query.value = props.modelValue?.name ?? ''
}
</script>

<template>
  <div class="label-select">
    <div class="field">
      <input
        v-model="query"
        data-test="label-input"
        :placeholder="props.placeholder"
        @focus="open = true"
        @input="open = true"
        @blur="close"
      />
      <button
        v-if="props.modelValue"
        type="button"
        data-test="label-clear"
        aria-label="Clear label"
        @click="select(null)"
      >
        <X :size="12" aria-hidden="true" />
      </button>
    </div>
    <ul v-if="open" class="mn-menu" data-test="label-options">
      <li
        v-for="l in matches"
        :key="l.id"
        data-test="label-option"
        :class="{ selected: props.modelValue?.id === l.id }"
        @mousedown.prevent="select(l)"
      >
        {{ l.name }}
      </li>
      <li
        v-if="filtering && !exactMatch"
        data-test="label-create"
        class="create"
        @mousedown.prevent="createNew"
      >
        Create “{{ trimmed }}”
      </li>
      <li v-if="matches.length === 0 && !filtering" class="hint">No labels yet</li>
    </ul>
  </div>
</template>

<style scoped>
.label-select {
  position: relative;
}
.field {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-bg);
}
.field button {
  display: inline-flex;
  border: none;
  background: transparent;
  padding: 0;
  cursor: pointer;
  color: var(--color-text-muted);
}
input {
  flex: 1;
  min-width: 120px;
  border: none;
  outline: none;
  background: transparent;
  color: var(--color-text);
}
</style>
