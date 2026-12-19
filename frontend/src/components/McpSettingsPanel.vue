<script setup lang="ts">
import { onMounted, ref } from 'vue'

import { getMcpStatus, issueMcpToken, type McpStatus } from '@/api/settings'
import { useServerRefresh } from '@/stores/dataSync'

const status = ref<McpStatus | null>(null)
const issued = ref<{ generation: string; token: string } | null>(null)
const busy = ref(false)
const checking = ref(false)
const copied = ref(false)
const error = ref('')
const tokenField = ref<HTMLInputElement | null>(null)

function dismissToken(): void {
  issued.value = null
  copied.value = false
}

async function refresh(): Promise<boolean> {
  checking.value = true
  try {
    status.value = await getMcpStatus()
    if (issued.value && issued.value.generation !== status.value.generation) {
      dismissToken()
      error.value = 'MCP access changed. Use the current token or regenerate it.'
    }
    return true
  } catch {
    error.value = 'Could not check MCP access.'
    return false
  } finally {
    checking.value = false
  }
}

onMounted(() => void refresh())
useServerRefresh(refresh, 'database', () => busy.value || checking.value)
useServerRefresh(refresh, 'connection', () => busy.value || checking.value)

async function generate(): Promise<void> {
  const current = status.value
  if (!current?.available || busy.value || checking.value) return
  busy.value = true
  error.value = ''
  try {
    const { token, ...updated } = await issueMcpToken(current.generation)
    status.value = updated
    issued.value = { generation: updated.generation, token }
    await refresh()
  } catch (err) {
    await refresh()
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    busy.value = false
  }
}

function selectToken(): void {
  tokenField.value?.focus()
  tokenField.value?.select()
}

async function copy(): Promise<void> {
  if (!issued.value || busy.value || checking.value) return
  busy.value = true
  error.value = ''
  try {
    if (!(await refresh())) {
      selectToken()
      error.value =
        'Could not check whether this token is current. You can copy it manually.'
      return
    }
    if (!issued.value) return
    await navigator.clipboard.writeText(issued.value.token)
    copied.value = true
  } catch {
    selectToken()
    error.value = 'Clipboard access is unavailable. Copy the selected token manually.'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div v-if="status?.available" class="mcp-settings" data-test="mcp-settings">
    <h3 class="mn-section-title">MCP client access</h3>
    <p>
      Use Streamable HTTP at <code>/mcp</code> and set the client's bearer token.
      Regenerating replaces the token immediately. Reconnect clients with the new token.
    </p>
    <div v-if="issued" class="mcp-token">
      <label>
        New MCP token. Copy it now. Settings shows it only once.
        <input
          ref="tokenField"
          class="mn-input mn-input--block"
          type="text"
          readonly
          spellcheck="false"
          autocomplete="off"
          :value="issued.token"
        />
      </label>
      <div class="mcp-actions">
        <button
          type="button"
          class="mn-btn mn-btn--primary"
          :disabled="busy || checking"
          @click="copy"
        >
          Copy token
        </button>
        <button type="button" class="mn-btn" @click="dismissToken">Done</button>
        <span v-if="copied" role="status">Token copied</span>
      </div>
    </div>
    <button
      v-else
      type="button"
      class="mn-btn mn-btn--primary-outline"
      :disabled="busy || checking"
      @click="generate"
    >
      {{ status.configured ? 'Regenerate token' : 'Generate token' }}
    </button>
    <p v-if="error" class="mn-error" role="alert">{{ error }}</p>
  </div>
</template>

<style scoped>
.mcp-settings {
  margin-top: var(--space-4);
}

.mcp-token,
.mcp-actions {
  gap: var(--space-2);
}

.mcp-token {
  display: grid;
}

.mcp-actions {
  display: flex;
  align-items: center;
}
</style>
