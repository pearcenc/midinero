<script setup lang="ts">
import { onMounted, ref, toRaw } from 'vue'

import {
  acceptPlaybookDraft,
  cancelPlaybookDraft,
  playbookRevisions,
  reviewPlaybookDraft,
} from '@/api/playbooks'
import type { PlaybookBody, PlaybookDraft } from '@/api/playbooks'
import PlaybookContentEditor from '@/components/PlaybookContentEditor.vue'
import PlaybookRevisionDiff from '@/components/PlaybookRevisionDiff.vue'

const props = defineProps<{ draft: PlaybookDraft }>()
const emit = defineEmits<{ close: []; saved: [title: string] }>()
const current = ref(props.draft)
const body = ref(structuredClone(toRaw(props.draft.body)))
const baseline = ref<PlaybookBody>()
const confirmed = ref(false)
const reviewing = ref(props.draft.state === 'review')
const busy = ref(false)
const error = ref('')

async function run(action: () => Promise<void>): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    await action()
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    busy.value = false
  }
}

async function review(): Promise<void> {
  for (const key of [
    'aliases',
    'procedure',
    'success_checks',
    'pause_conditions',
  ] as const) {
    body.value[key] = body.value[key].map((line) => line.trim()).filter(Boolean)
  }
  current.value = await reviewPlaybookDraft(current.value, body.value, confirmed.value)
  body.value = structuredClone(toRaw(current.value.body))
  reviewing.value = true
}

onMounted(async () => {
  const id = props.draft.playbook_id
  if (!id) return
  const versions = await playbookRevisions(id).catch(() => [])
  baseline.value = versions.find(
    (item) => item.revision === props.draft.base_revision,
  )?.body
})
</script>

<template>
  <section class="draft" aria-labelledby="playbook-draft-heading">
    <h3 id="playbook-draft-heading">
      {{ reviewing ? 'Review playbook save' : 'Draft a playbook' }}
    </h3>
    <p>{{ current.evidence.status }}</p>
    <p v-if="error" class="mn-error" role="alert">{{ error }}</p>
    <form @submit.prevent="run(review)">
      <PlaybookContentEditor
        :key="String(reviewing)"
        v-model="body"
        :readonly="reviewing || !current.evidence.ready"
      />
      <PlaybookRevisionDiff
        v-if="reviewing && baseline"
        :before="baseline"
        :after="body"
      />
      <label v-if="!reviewing && current.evidence.ready">
        <input v-model="confirmed" type="checkbox" /> I verified the task outcome and
        checked this draft for private information.
      </label>
      <div class="actions">
        <button
          v-if="!reviewing && current.evidence.ready"
          class="mn-btn mn-btn--primary"
          type="submit"
          :disabled="busy || !confirmed"
        >
          Review save
        </button>
        <template v-if="reviewing">
          <button
            class="mn-btn mn-btn--primary"
            type="button"
            :disabled="busy"
            @click="
              run(async () =>
                emit('saved', (await acceptPlaybookDraft(current)).body.title),
              )
            "
          >
            Save playbook
          </button>
          <button class="mn-btn" type="button" @click="reviewing = false">Edit</button>
        </template>
        <button
          class="mn-btn"
          type="button"
          :disabled="busy"
          @click="
            run(async () => {
              await cancelPlaybookDraft(current)
              emit('close')
            })
          "
        >
          Discard draft
        </button>
        <button class="mn-btn" type="button" @click="emit('close')">Close</button>
      </div>
    </form>
  </section>
</template>

<style scoped>
.draft {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 16px 20px;
}
.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 10px;
}
</style>
