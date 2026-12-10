<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'

import { usePayeesStore } from '@/stores/payees'

import type { Payee } from '@/api/types'

const props = withDefaults(
  defineProps<{
    modelValue: Payee | null
    placeholder?: string
  }>(),
  { placeholder: 'Pay to / Receive from' },
)

const emit = defineEmits<{ (e: 'update:modelValue', payee: Payee | null): void }>()

const store = usePayeesStore()
const query = ref('')
const open = ref(false)

watch(
  () => props.modelValue,
  (payee) => {
    query.value = payee?.name ?? ''
  },
  { immediate: true },
)

onMounted(() => {
  void store.load()
})

const trimmed = computed(() => query.value.trim())

const matches = computed(() => {
  const t = trimmed.value.toLowerCase()
  if (!t) {
    return store.payees
  }
  return store.payees.filter((p) => p.name.toLowerCase().includes(t))
})

const exactMatch = computed(() =>
  store.payees.find((p) => p.name.toLowerCase() === trimmed.value.toLowerCase()),
)

function select(payee: Payee) {
  emit('update:modelValue', payee)
  query.value = payee.name
  open.value = false
}

async function createNew() {
  const payee = await store.ensure(trimmed.value)
  emit('update:modelValue', payee)
  query.value = payee.name
  open.value = false
}
</script>

<template>
  <div class="payee-input">
    <input
      v-model="query"
      class="mn-input mn-input--block"
      data-test="payee-input"
      :placeholder="props.placeholder"
      @focus="open = true"
      @input="open = true"
    />
    <ul v-if="open" class="mn-menu" data-test="payee-options">
      <li
        v-for="p in matches"
        :key="p.id"
        data-test="payee-option"
        @mousedown.prevent="select(p)"
      >
        {{ p.name }}
      </li>
      <li
        v-if="trimmed && !exactMatch"
        data-test="payee-create"
        class="create"
        @mousedown.prevent="createNew"
      >
        Create “{{ trimmed }}”
      </li>
      <li v-if="matches.length === 0 && !trimmed" class="hint">No payees yet</li>
    </ul>
  </div>
</template>

<style scoped>
.payee-input {
  position: relative;
}
</style>
