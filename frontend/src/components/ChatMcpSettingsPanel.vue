<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'

import {
  deleteChatMcpService,
  discoverChatMcpTools,
  listChatMcpServices,
  saveChatMcpService,
  type ChatMcpService,
  type ChatMcpServiceInput,
} from '@/api/settings'

const services = ref<ChatMcpService[]>([])
const draft = ref<ChatMcpServiceInput>()
const editingId = ref<string>()
const discovered = ref<string[]>()
const savedTools = ref<string[]>([])
const busy = ref(false)
const error = ref('')
const ready = ref(false)

async function run(action: () => Promise<void>) {
  busy.value = true
  error.value = ''
  try {
    await action()
  } catch (cause) {
    error.value =
      cause instanceof Error ? cause.message : 'Could not update MCP services.'
  } finally {
    busy.value = false
  }
}

onMounted(() =>
  run(async () => {
    services.value = await listChatMcpServices()
    ready.value = true
  }),
)

function edit(service?: ChatMcpService) {
  editingId.value = service?.id
  discovered.value = undefined
  savedTools.value = service?.tools ?? []
  error.value = ''
  draft.value = service
    ? {
        name: service.name,
        url: service.url,
        transport: service.transport,
        tools: [...service.tools],
        enabled: service.enabled,
        capture_downloads: service.capture_downloads,
      }
    : { name: '', url: '', transport: 'streamable_http', tools: [], enabled: false }
}

watch(
  () => [draft.value?.url, draft.value?.transport],
  () => {
    discovered.value = undefined
  },
)

function discover() {
  const current = draft.value
  if (!current) return
  void run(async () => {
    discovered.value = await discoverChatMcpTools(current)
  })
}

function save() {
  const current = draft.value
  if (!current) return
  void run(async () => {
    const saved = await saveChatMcpService(
      current.capture_downloads &&
        (current.transport !== 'streamable_http' ||
          !current.tools.includes('browser_capture_downloads'))
        ? { ...current, capture_downloads: false }
        : current,
      editingId.value,
    )
    services.value = [
      ...services.value.filter((service) => service.id !== saved.id),
      saved,
    ]
    draft.value = undefined
  })
}

function remove() {
  const id = editingId.value
  if (!id) return
  void run(async () => {
    await deleteChatMcpService(id)
    services.value = services.value.filter((service) => service.id !== id)
    draft.value = undefined
  })
}
</script>

<template>
  <h2 class="mn-section-title">Chat MCP services</h2>
  <p class="muted">
    Connect trusted services to chats with Data access enabled. Only select tools that
    handle data safe to send to your chat model. Chat can ask for approval once or for
    the conversation.
  </p>
  <p v-if="error" role="alert">{{ error }}</p>
  <ul v-if="services.length" class="services">
    <li v-for="service in services" :key="service.id">
      <span>{{ service.name }} · {{ service.enabled ? 'Enabled' : 'Disabled' }}</span>
      <button
        class="mn-btn"
        type="button"
        :disabled="busy || !!draft"
        @click="edit(service)"
      >
        Edit {{ service.name }}
      </button>
    </li>
  </ul>
  <p v-else-if="ready && !draft" class="muted">No chat MCP services configured.</p>
  <button
    v-if="ready && !draft"
    class="mn-btn"
    type="button"
    :disabled="busy"
    @click="edit()"
  >
    Add MCP service
  </button>

  <form v-if="draft" @submit.prevent="save">
    <fieldset :disabled="busy" class="editor">
      <label>
        Name
        <input v-model.trim="draft.name" required maxlength="80" />
      </label>
      <label>
        Endpoint URL
        <input v-model.trim="draft.url" type="url" required maxlength="2048" />
      </label>
      <label>
        Transport
        <select v-model="draft.transport">
          <option value="streamable_http">Streamable HTTP</option>
          <option value="sse">SSE (legacy)</option>
        </select>
      </label>
      <button
        class="mn-btn"
        type="button"
        :disabled="!draft.url || !draft.name"
        @click="discover"
      >
        Discover tools
      </button>
      <fieldset v-if="savedTools.length || discovered" class="tools">
        <legend>Tools available to chat</legend>
        <p v-if="!discovered?.length && !savedTools.length" class="muted">
          No tools found.
        </p>
        <label
          v-for="tool in [...new Set([...savedTools, ...(discovered ?? [])])]"
          :key="tool"
        >
          <input v-model="draft.tools" type="checkbox" :value="tool" />
          {{ tool }}
        </label>
      </fieldset>
      <label
        v-if="
          draft.transport === 'streamable_http' &&
          draft.tools.includes('browser_capture_downloads')
        "
      >
        <input v-model="draft.capture_downloads" type="checkbox" />
        Enable reviewed Playwright download handoff
      </label>
      <label><input v-model="draft.enabled" type="checkbox" /> Enabled in chat</label>
      <div class="actions">
        <button class="mn-btn" type="submit">Save</button>
        <button class="mn-btn" type="button" @click="draft = undefined">Cancel</button>
        <button v-if="editingId" class="mn-btn" type="button" @click="remove">
          Remove service
        </button>
      </div>
    </fieldset>
  </form>
</template>

<style scoped>
.services,
.editor,
.tools {
  display: grid;
  gap: 0.75rem;
}
.services li,
.actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.75rem;
}
.editor {
  justify-items: start;
}
.editor label {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}
</style>
