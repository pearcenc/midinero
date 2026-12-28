<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'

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
  service: ToolPolicyService
  row: ToolPolicyRow
  mode: ToolPolicyMode | 'inherit'
}>()
const labels: Record<ToolPolicyMode, string> = {
  prompt: 'Prompt',
  session: 'Allow for session',
  always: 'Always allow',
}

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
  const service = policies.value?.services.find((value) => value.id === item.service_id)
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
      <section v-for="service in policies.services" :key="service.id">
        <fieldset
          v-for="row in [service.policy, ...service.tools]"
          :key="row.tool ?? service.id"
          :class="{ child: row.tool }"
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
            v-if="row.tool && row.direct"
            type="button"
            class="mn-btn mn-btn--sm"
            @click="edit = { service, row, mode: 'inherit' }"
          >
            Use service default
          </button>
          <div v-if="edit?.row === row" class="policy-edit">
            <p v-if="edit.mode === 'inherit'">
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
      <section aria-labelledby="builtin-tool-approvals-title">
        <h4 id="builtin-tool-approvals-title">Built-in tools</h4>
        <p v-if="!policies.enabled">Unavailable while Data access is off.</p>
        <dl class="builtin-policies">
          <div v-for="tool in policies.builtins" :key="tool.name">
            <dt>{{ tool.name }}</dt>
            <dd v-if="tool.review"><strong>Prompt</strong> · Exact-change review</dd>
            <dd v-else>
              No approval required
              <small v-if="tool.opens_import_preview">
                · Import commit requires separate review
              </small>
            </dd>
          </div>
        </dl>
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
.builtin-policies {
  margin: 8px 0;
}
.builtin-policies > div {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 4px 12px;
  padding: 8px 0;
  border-bottom: 1px solid var(--color-border);
  overflow-wrap: anywhere;
}
.builtin-policies dd {
  margin: 0;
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
