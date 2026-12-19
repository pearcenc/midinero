<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'

import { cancelCodexLogin, getCodexStatus, startCodexLogin } from '@/api/settings'
import { useServerRefresh } from '@/stores/dataSync'
import type { CodexLogin, CodexStatus } from '@/api/types'

const emit = defineEmits<{ 'signed-in': [] }>()
const status = ref<CodexStatus | null>(null)
const device = ref<CodexLogin | null>(null)
const busy = ref(false)
const error = ref<string | null>(null)
let statusRead = 0
let timer: ReturnType<typeof setInterval> | null = null

const canSignIn = computed(
  () => status.value?.state === 'signed_out' || status.value?.state === 'failed',
)

function stopPolling(): void {
  if (timer !== null) clearInterval(timer)
  timer = null
}

async function refresh(): Promise<void | false> {
  const request = ++statusRead
  try {
    const wasPending = status.value?.state === 'pending'
    const next = await getCodexStatus()
    if (request !== statusRead) return
    status.value = next
    if (next.state === 'pending') {
      if (timer === null) timer = setInterval(() => void refresh(), 2000)
    } else {
      stopPolling()
      device.value = null
      if (wasPending && next.state === 'signed_in') emit('signed-in')
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
    return false
  }
}

async function signIn(): Promise<void> {
  busy.value = true
  error.value = null
  try {
    device.value = await startCodexLogin()
    await refresh()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
    await refresh()
  } finally {
    busy.value = false
  }
}

async function cancel(): Promise<void> {
  busy.value = true
  error.value = null
  statusRead++
  stopPolling()
  device.value = null
  try {
    status.value = await cancelCodexLogin()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    busy.value = false
  }
}

onMounted(() => void refresh())
useServerRefresh(refresh, 'runtime', () => busy.value)
onUnmounted(stopPolling)
</script>

<template>
  <section class="codex-panel" data-test="codex-panel">
    <h3 class="mn-section-title sub">Codex sign-in</h3>
    <p v-if="!status" class="muted" data-test="codex-loading">
      Reading sign-in status…
    </p>
    <template v-else>
      <p data-test="codex-state">
        {{
          {
            signed_out: 'Not signed in',
            pending: 'Waiting for approval',
            signed_in: 'Signed in',
            failed: 'Sign-in failed',
          }[status.state]
        }}
      </p>
      <p v-if="status.reason" class="codex-error" data-test="codex-reason">
        {{ status.reason }}
      </p>
      <div v-if="device" data-test="codex-device">
        <p>
          Open
          <a
            :href="device.verification_url"
            target="_blank"
            rel="noopener noreferrer"
            data-test="codex-link"
            >{{ device.verification_url }}</a
          >
          and enter this one-time code:
        </p>
        <code data-test="codex-code">{{ device.user_code }}</code>
        <p class="muted">Expires {{ new Date(device.expires_at).toLocaleString() }}.</p>
      </div>
      <p
        v-else-if="status.state === 'pending'"
        class="muted"
        data-test="codex-pending-elsewhere"
      >
        A sign-in started elsewhere. Cancel it to get a new code here.
      </p>
      <div class="codex-actions">
        <button
          v-if="canSignIn"
          type="button"
          class="mn-btn mn-btn--accent"
          :disabled="busy"
          data-test="codex-sign-in"
          @click="signIn"
        >
          {{ status.state === 'failed' ? 'Sign in again' : 'Sign in' }}
        </button>
        <button
          v-if="status.state === 'pending'"
          type="button"
          class="mn-btn mn-btn--ghost"
          :disabled="busy"
          data-test="codex-cancel"
          @click="cancel"
        >
          Cancel
        </button>
        <button
          v-if="status.state === 'signed_in'"
          type="button"
          class="mn-btn mn-btn--ghost-danger"
          :disabled="busy"
          data-test="codex-sign-out"
          @click="cancel"
        >
          Sign out
        </button>
      </div>
    </template>
    <p v-if="error" class="codex-error" data-test="codex-error">{{ error }}</p>
  </section>
</template>

<style scoped>
.codex-panel {
  display: grid;
  gap: 8px;
  margin-top: 12px;
  padding: 10px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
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
