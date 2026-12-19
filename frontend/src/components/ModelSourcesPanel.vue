<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import {
  createModelEndpoint,
  deleteModelEndpoint,
  deleteModelToken,
  getModelSources,
  replaceModelToken,
  selectModelSource,
  updateModelEndpoint,
} from '@/api/settings'
import type {
  ModelCatalog,
  ModelEndpoint,
  ModelEndpointInput,
  ModelSources,
} from '@/api/types'

const props = defineProps<{ catalog?: ModelCatalog | null; sources: ModelSources }>()
const emit = defineEmits<{
  'sources-changed': [sources: ModelSources]
  'editing-changed': [blocked: boolean]
}>()

const editing = ref<string | null>(null)
const draft = ref<ModelEndpointInput>(emptyDraft())
const token = ref('')
const baseline = ref(JSON.stringify(draft.value))
const busy = ref(false)
const error = ref<string | null>(null)

const activeEndpoint = computed(() =>
  props.sources.endpoints.find((item) => item.id === props.sources.active_source),
)
const editingEndpoint = computed(() =>
  props.sources.endpoints.find((item) => item.id === editing.value),
)
const catalogForEdit = computed(() =>
  editing.value && editing.value === props.sources.active_source ? props.catalog : null,
)

watch(
  () =>
    busy.value || token.value !== '' || JSON.stringify(draft.value) !== baseline.value,
  (blocked) => emit('editing-changed', blocked),
)

function emptyDraft(): ModelEndpointInput {
  return { name: '', base_url: '', wire_api: 'chat', models: {}, efforts: {} }
}

function copyEndpoint(endpoint: ModelEndpoint): ModelEndpointInput {
  return {
    name: endpoint.name,
    base_url: endpoint.base_url,
    wire_api: endpoint.wire_api,
    models: { ...endpoint.models },
    efforts: { ...endpoint.efforts },
  }
}

function chooseEdit(id: string): void {
  editing.value = id || null
  const endpoint = props.sources.endpoints.find((item) => item.id === id)
  draft.value = endpoint ? copyEndpoint(endpoint) : emptyDraft()
  baseline.value = JSON.stringify(draft.value)
  token.value = ''
  error.value = null
}

async function select(source: string): Promise<void> {
  busy.value = true
  error.value = null
  try {
    emit('sources-changed', await selectModelSource(source))
    chooseEdit(source)
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    busy.value = false
  }
}

async function save(): Promise<void> {
  busy.value = true
  error.value = null
  try {
    if (editing.value) {
      emit('sources-changed', await updateModelEndpoint(editing.value, draft.value))
      baseline.value = JSON.stringify(draft.value)
    } else {
      const created = await createModelEndpoint(draft.value)
      emit('sources-changed', await selectModelSource(created.id))
      chooseEdit(created.id)
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    busy.value = false
  }
}

async function remove(): Promise<void> {
  if (!editing.value) return
  busy.value = true
  error.value = null
  try {
    emit('sources-changed', await deleteModelEndpoint(editing.value))
    chooseEdit('')
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    busy.value = false
  }
}

async function replaceToken(): Promise<void> {
  if (!editing.value || !token.value) return
  busy.value = true
  error.value = null
  try {
    await replaceModelToken(editing.value, token.value)
    token.value = ''
    emit('sources-changed', await getModelSources())
  } catch (err) {
    token.value = ''
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    busy.value = false
  }
}

async function clearToken(): Promise<void> {
  if (!editing.value) return
  busy.value = true
  error.value = null
  try {
    await deleteModelToken(editing.value)
    token.value = ''
    emit('sources-changed', await getModelSources())
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    busy.value = false
  }
}

function setRoute(group: 'models' | 'efforts', value: string): void {
  draft.value = {
    ...draft.value,
    [group]: { ...draft.value[group], chat: value },
  }
}

watch(
  () => props.sources,
  (sources, previous) => {
    if (
      sources.active_source !== previous?.active_source &&
      sources.active_source !== 'codex'
    ) {
      chooseEdit(sources.active_source)
    } else if (
      editing.value &&
      !busy.value &&
      !token.value &&
      JSON.stringify(draft.value) === baseline.value
    ) {
      chooseEdit(editing.value)
    }
  },
  { immediate: true },
)
</script>

<template>
  <section class="sources-panel" data-test="model-sources-panel">
    <h3 class="mn-section-title sub">Custom API</h3>
    <label class="field-label" for="model-source-select">Active API</label>
    <select
      id="model-source-select"
      class="mn-input"
      :value="sources.active_source === 'codex' ? '' : sources.active_source"
      :disabled="busy || sources.endpoints.length === 0"
      data-test="model-source-select"
      @change="select(($event.target as HTMLSelectElement).value)"
    >
      <option value="" disabled>Select an API</option>
      <option
        v-for="endpoint in sources.endpoints"
        :key="endpoint.id"
        :value="endpoint.id"
      >
        {{ endpoint.name }} — {{ endpoint.base_url }}
      </option>
    </select>
    <p v-if="activeEndpoint" class="muted" data-test="active-model-source">
      Next model call: {{ activeEndpoint.name }} ({{ activeEndpoint.base_url }}).
    </p>
    <p v-else class="muted">Add an endpoint to activate this configuration.</p>
    <p
      v-if="activeEndpoint && !activeEndpoint.token_configured"
      class="codex-error"
      data-test="source-missing-token"
    >
      This endpoint needs a token before it can answer.
    </p>

    <h4 class="mn-section-title sub">Manage custom endpoints</h4>
    <label class="field-label" for="endpoint-edit-select">Endpoint to edit</label>
    <select
      id="endpoint-edit-select"
      class="mn-input"
      :value="editing ?? ''"
      :disabled="busy"
      data-test="endpoint-edit-select"
      @change="chooseEdit(($event.target as HTMLSelectElement).value)"
    >
      <option value="">Add an endpoint</option>
      <option
        v-for="endpoint in sources.endpoints"
        :key="endpoint.id"
        :value="endpoint.id"
      >
        {{ endpoint.name }}
      </option>
    </select>
    <div class="endpoint-fields">
      <label>
        Name
        <input v-model="draft.name" data-test="endpoint-name" autocomplete="off" />
      </label>
      <label>
        Base URL
        <input
          v-model="draft.base_url"
          data-test="endpoint-url"
          autocomplete="off"
          placeholder="https://api.example.com/v1"
        />
      </label>
      <label>
        API format
        <select v-model="draft.wire_api" class="mn-input" data-test="endpoint-wire-api">
          <option value="chat">Chat Completions</option>
          <option value="responses">Responses</option>
        </select>
      </label>
    </div>
    <p
      v-if="!catalogForEdit?.available"
      class="muted"
      data-test="endpoint-catalog-fallback"
    >
      {{
        catalogForEdit?.problem || 'Model list unavailable; enter model names manually.'
      }}
    </p>
    <datalist id="endpoint-model-options">
      <option
        v-for="model in catalogForEdit?.models ?? []"
        :key="model.id"
        :value="model.id"
      />
    </datalist>
    <div class="route-row">
      <label>
        Chat model
        <input
          :value="draft.models.chat ?? ''"
          list="endpoint-model-options"
          data-test="endpoint-model-chat"
          @input="setRoute('models', ($event.target as HTMLInputElement).value)"
        />
      </label>
      <label>
        Reasoning effort (optional)
        <input
          :value="draft.efforts.chat ?? ''"
          data-test="endpoint-effort-chat"
          @input="setRoute('efforts', ($event.target as HTMLInputElement).value)"
        />
      </label>
    </div>
    <div class="codex-actions">
      <button
        type="button"
        class="mn-btn mn-btn--accent"
        :disabled="busy"
        data-test="save-endpoint"
        @click="save"
      >
        {{ editing ? 'Save endpoint' : 'Add endpoint' }}
      </button>
      <button
        v-if="editing"
        type="button"
        class="mn-btn mn-btn--ghost-danger"
        :disabled="busy"
        data-test="delete-endpoint"
        @click="remove"
      >
        Remove endpoint
      </button>
    </div>
    <div v-if="editing" class="token-controls">
      <p data-test="endpoint-token-status">
        Token:
        {{ editingEndpoint?.token_configured ? 'configured' : 'not configured' }}
      </p>
      <label>
        Replace token
        <input
          v-model="token"
          type="password"
          autocomplete="new-password"
          data-test="endpoint-token"
        />
      </label>
      <div class="codex-actions">
        <button
          type="button"
          class="mn-btn mn-btn--accent"
          :disabled="busy || !token"
          data-test="replace-endpoint-token"
          @click="replaceToken"
        >
          Replace token
        </button>
        <button
          type="button"
          class="mn-btn mn-btn--ghost-danger"
          :disabled="busy || !editingEndpoint?.token_configured"
          data-test="remove-endpoint-token"
          @click="clearToken"
        >
          Remove token
        </button>
      </div>
    </div>
    <p v-if="error" class="codex-error" data-test="model-source-error">{{ error }}</p>
  </section>
</template>

<style scoped>
.sources-panel,
.endpoint-fields,
.token-controls {
  display: grid;
  gap: 8px;
}
.sources-panel {
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  padding: 10px 12px;
  margin: 12px 0;
}
.endpoint-fields label,
.route-row label,
.token-controls label {
  display: grid;
  gap: 4px;
}
.route-row {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.codex-actions {
  display: flex;
  gap: 8px;
}
.codex-error {
  color: var(--color-danger);
}
.muted {
  color: var(--color-text-muted);
}
</style>
