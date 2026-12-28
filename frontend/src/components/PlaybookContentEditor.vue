<script setup lang="ts">
import { onMounted, ref } from 'vue'
import {
  PLAYBOOK_FIELDS,
  displayPlaybookField,
  playbookReferences,
} from '@/api/playbooks'
import type { PlaybookBody, PlaybookReference } from '@/api/playbooks'

const body = defineModel<PlaybookBody>({ required: true })
const props = defineProps<{ readonly?: boolean }>()
const options = ref<{ label: string; reference: PlaybookReference }[]>([])
const reference = ref('')
const error = ref('')

onMounted(async () => {
  if (props.readonly) return
  try {
    options.value = await playbookReferences()
  } catch {
    error.value = 'Could not load current account and tool references.'
  }
})

function addReference(): void {
  if (!reference.value) return
  const selected = options.value[Number(reference.value)]?.reference
  if (!selected) return
  const key = JSON.stringify(selected)
  if (!body.value.references.some((item) => JSON.stringify(item) === key)) {
    body.value.references.push(selected)
  }
  reference.value = ''
}

function lines(event: Event): string[] {
  return (event.target as HTMLTextAreaElement).value.split('\n')
}

function setLines(
  key: 'aliases' | 'procedure' | 'success_checks' | 'pause_conditions',
  event: Event,
): void {
  body.value[key] = lines(event)
}
</script>

<template>
  <div v-if="readonly" class="playbook-fields">
    <dl>
      <template v-for="[key, label] in PLAYBOOK_FIELDS" :key="key">
        <dt>{{ label }}</dt>
        <dd>{{ displayPlaybookField(body[key]) || 'None' }}</dd>
      </template>
    </dl>
  </div>
  <div v-else class="playbook-fields">
    <p>
      Use reusable steps. Leave out private details, credentials, file handles and prior
      approvals.
    </p>
    <label>Title <input v-model.trim="body.title" required maxlength="100" /></label>
    <label>Scope <input v-model.trim="body.scope" required maxlength="260" /></label>
    <label
      v-for="key in [
        'aliases',
        'procedure',
        'success_checks',
        'pause_conditions',
      ] as const"
      :key="key"
    >
      {{ PLAYBOOK_FIELDS.find(([field]) => field === key)?.[1] }} (one per line)
      <textarea
        :value="body[key].join('\n')"
        :required="key !== 'aliases'"
        rows="3"
        @input="setLines(key, $event)"
      />
    </label>
    <fieldset>
      <legend>References</legend>
      <ul v-if="body.references.length">
        <li v-for="(item, index) in body.references" :key="JSON.stringify(item)">
          {{ displayPlaybookField([item]) }}
          <button
            type="button"
            class="mn-btn mn-btn--sm"
            @click="body.references.splice(index, 1)"
          >
            Remove
          </button>
        </li>
      </ul>
      <p v-if="error" class="mn-error" role="alert">{{ error }}</p>
      <label v-if="options.length">
        Add an account or configured tool
        <select v-model="reference" @change="addReference">
          <option value="">Choose a reference</option>
          <option
            v-for="(option, index) in options"
            :key="index"
            :value="String(index)"
          >
            {{ option.label }}
          </option>
        </select>
      </label>
    </fieldset>
  </div>
</template>

<style scoped>
.playbook-fields {
  display: grid;
  gap: 10px;
}
label {
  display: grid;
  gap: 4px;
}
input,
textarea,
select {
  width: 100%;
}
dd {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  margin: 0 0 8px;
}
dt {
  font-weight: 600;
}
</style>
