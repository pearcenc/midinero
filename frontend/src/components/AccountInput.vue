<script setup lang="ts">
import { computed, onMounted } from 'vue'

import { useAccountsStore } from '@/stores/accounts'

const props = withDefaults(
  defineProps<{
    modelValue: number | null
    placeholder?: string
  }>(),
  { placeholder: 'Select an account…' },
)

const emit = defineEmits<{ (e: 'update:modelValue', id: number | null): void }>()

const store = useAccountsStore()

onMounted(() => {
  void store.load()
})

// A recurring series can only target a bank (checking/savings) account — a
// credit account is a payer of its own ledger, not a bill's pay-from account
// (enforced on the backend too, in `services._require_bank_account`).
const bankAccounts = computed(() =>
  store.accounts.filter((a) => a.kind === 'checking' || a.kind === 'savings'),
)

function onChange(event: Event) {
  const value = (event.target as HTMLSelectElement).value
  emit('update:modelValue', value ? Number(value) : null)
}
</script>

<template>
  <select
    data-test="account-input"
    class="mn-input mn-input--block"
    :value="props.modelValue ?? ''"
    @change="onChange"
  >
    <option value="" disabled selected>{{ props.placeholder }}</option>
    <option v-for="account in bankAccounts" :key="account.id" :value="account.id">
      {{ account.name }}
    </option>
    <option v-if="bankAccounts.length === 0" value="" disabled>
      No bank accounts yet
    </option>
  </select>
</template>
