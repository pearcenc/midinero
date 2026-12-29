<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'

import { getToolPolicies, setToolPolicy } from '@/api/chat'
import type {
  ToolPolicies,
  ToolPolicyMode,
  ToolPolicyRow,
  ToolPolicyService,
} from '@/api/chat'

const props = defineProps<{ sessionId: number; toolsEnabled: boolean }>()
const emit = defineEmits<{ close: [] }>()
const policies = ref<ToolPolicies>()
const error = ref('')
const busy = ref(false)
const heading = ref<HTMLElement>()
const edit = ref<{
  service: Pick<ToolPolicyService, 'id' | 'revision'>
  row: ToolPolicyRow
  mode: ToolPolicyMode | 'inherit'
}>()
const labels: Record<ToolPolicyMode, string> = {
  prompt: 'Prompt',
  session: 'Allow for session',
  always: 'Always allow',
}

const groups = computed(() => {
  const current = policies.value
  if (!current) return []
  return [
    ...current.services.map((service) => ({
      ...service,
      builtin: false,
      rows: [service.policy, ...service.tools],
    })),
    {
      id: 'builtin',
      name: 'Built-in tools',
      revision: current.builtin_revision,
      enabled: true,
      exceptions: 0,
      builtin: true,
      policy: undefined,
      rows: current.builtins.map((tool) => tool.policy),
    },
  ]
})

async function load(): Promise<void> {
  const id = props.sessionId
  try {
    const next = await getToolPolicies(id)
    if (id === props.sessionId) policies.value = next
  } catch (cause) {
    if (id === props.sessionId) error.value = String(cause)
  }
}

watch(
  () => [props.sessionId, props.toolsEnabled],
  () => {
    edit.value = undefined
    void load()
  },
  { immediate: true },
)
void nextTick(() => heading.value?.focus())

async function save(): Promise<void> {
  if (!edit.value || busy.value) return
  const { service, row, mode } = edit.value
  busy.value = true
  error.value = ''
  try {
    await setToolPolicy(props.sessionId, service, row.tool, mode)
    edit.value = undefined
    await load()
  } catch (cause) {
    error.value = String(cause)
  } finally {
    busy.value = false
  }
}

function historyLabel(item: ToolPolicies['history'][number]): string {
  if (item.action === 'data_access_disabled')
    return 'Cleared session rules when Data access was turned off'
  if (item.action === 'chat_archived')
    return 'Cleared session rules when the chat was archived'
  const service = groups.value.find((value) => value.id === item.service_id)
  const mode =
    item.action === 'inherit'
      ? 'Use service default'
      : labels[item.action as ToolPolicyMode]
  return [service?.name ?? item.service_id, item.tool, mode].filter(Boolean).join(' · ')
}
</script>

<template>
  <section
    class="tool-approvals"
    aria-labelledby="tool-approvals-title"
    @keydown.esc.stop="emit('close')"
  >
    <header>
      <h3 id="tool-approvals-title" ref="heading" tabindex="-1">Tool approvals</h3>
      <button type="button" class="mn-btn" @click="emit('close')">Close</button>
    </header>
    <p>
      Standing allows cover later calls with different arguments. Always allow applies
      to future chats on this installation and database.
    </p>
    <p v-if="error" class="mn-error" role="alert">{{ error }}</p>
    <p v-else-if="!policies" role="status">Loading tool policies…</p>
    <template v-if="policies">
      <h4>External MCP tools</h4>
      <p v-if="!policies.services.length">No external MCP services are configured.</p>
      <section
        v-for="service in groups"
        :key="service.id"
        :aria-labelledby="service.builtin ? 'builtin-tool-approvals-title' : undefined"
      >
        <h4 v-if="service.builtin" id="builtin-tool-approvals-title">Built-in tools</h4>
        <fieldset
          v-for="row in service.rows"
          :key="row.tool ?? service.id"
          :class="{ child: row.tool && !service.builtin }"
          :disabled="busy || !service.enabled"
        >
          <legend>
            {{ row.tool ?? service.name }}
            <small v-if="!row.tool && service.exceptions">
              · {{ service.exceptions }}
              {{ service.exceptions === 1 ? 'exception' : 'exceptions' }}</small
            >
          </legend>
          <small v-if="row.availability === 'unavailable'">Unavailable</small>
          <small v-else-if="row.availability === 'unknown'"
            >Availability unchecked</small
          >
          <small v-if="row.inherited"> · From service</small>
          <small v-if="service.builtin && row.tool === 'open_import'">
            Import commit requires separate review
          </small>
          <div class="modes">
            <label v-for="(label, mode) in labels" :key="mode">
              <input
                type="radio"
                :name="`${service.id}-${row.tool ?? 'service'}`"
                :checked="
                  edit?.row === row && edit.mode !== 'inherit'
                    ? edit.mode === mode
                    : row.mode === mode
                "
                :disabled="mode !== 'prompt' && !policies.enabled"
                @change="edit = { service, row, mode }"
              />
              {{ label }}
            </label>
          </div>
          <button
            v-if="row.tool && row.direct && !service.builtin"
            type="button"
            class="mn-btn mn-btn--sm"
            @click="edit = { service, row, mode: 'inherit' }"
          >
            Use service default
          </button>
          <div v-if="edit?.row === row" class="policy-edit">
            <p v-if="edit.mode === 'inherit' && service.policy">
              This removes this chat's and the durable tool override. The tool will use
              {{ labels[service.policy.mode] }} from the service.
            </p>
            <p v-else-if="edit.mode === 'session'">
              This sets a rule for this chat and replaces a direct durable allow.
            </p>
            <p v-else>
              This sets a durable rule and clears this chat's direct override.
            </p>
            <p v-if="row.durable_allow && edit.mode !== 'always'">
              The existing durable allow will be removed.
            </p>
            <button type="button" class="mn-btn mn-btn--primary" @click="save">
              Save policy
            </button>
            <button type="button" class="mn-btn" @click="edit = undefined">
              Cancel
            </button>
          </div>
        </fieldset>
      </section>
      <details v-if="policies.history.length">
        <summary>Policy history</summary>
        <ul>
          <li v-for="item in policies.history" :key="item.id">
            {{ new Date(item.at).toLocaleString() }} · {{ historyLabel(item) }}
          </li>
        </ul>
      </details>
    </template>
  </section>
</template>

<style scoped>
.tool-approvals {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 16px 20px;
}
header,
.modes {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
header {
  justify-content: space-between;
}
fieldset {
  border: 1px solid var(--color-border);
  margin: 10px 0;
  min-width: 0;
}
legend {
  font-weight: 600;
}
.child {
  margin-inline-start: 20px;
}
.policy-edit {
  margin-top: 8px;
}
.policy-edit button + button {
  margin-inline-start: 8px;
}
details {
  margin-top: 16px;
}
</style>
