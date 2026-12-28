<script setup lang="ts">
import { onMounted, ref, toRaw } from 'vue'

import {
  archivePlaybook,
  listPlaybooks,
  playbookRevisions,
  savePlaybook,
} from '@/api/playbooks'
import type { Playbook, PlaybookBody, PlaybookRevision } from '@/api/playbooks'
import PlaybookContentEditor from '@/components/PlaybookContentEditor.vue'
import PlaybookRevisionDiff from '@/components/PlaybookRevisionDiff.vue'
import { useIdentityStore } from '@/stores/identity'

const identity = useIdentityStore()
const query = ref('')
const items = ref<Playbook[]>([])
const selected = ref<Playbook>()
const history = ref<PlaybookRevision[]>([])
const compare = ref<PlaybookRevision>()
const body = ref<PlaybookBody>()
const editing = ref(false)
const reviewing = ref(false)
const error = ref('')
const busy = ref(false)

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

async function load(): Promise<void> {
  items.value = await listPlaybooks(query.value)
}

async function show(item: Playbook): Promise<void> {
  selected.value = item
  compare.value = undefined
  editing.value = false
  reviewing.value = false
  history.value = await playbookRevisions(item.id)
}

function edit(value?: PlaybookBody): void {
  body.value = value
    ? structuredClone(toRaw(value))
    : {
        title: '',
        scope: '',
        aliases: [],
        procedure: [],
        success_checks: [],
        pause_conditions: [],
        references: [],
      }
  editing.value = true
  reviewing.value = false
}

function newPlaybook(): void {
  selected.value = undefined
  compare.value = undefined
  history.value = []
  edit()
}

function review(): void {
  if (!body.value) return
  for (const key of [
    'aliases',
    'procedure',
    'success_checks',
    'pause_conditions',
  ] as const) {
    body.value[key] = body.value[key].map((line) => line.trim()).filter(Boolean)
  }
  reviewing.value = true
}

async function publish(): Promise<void> {
  if (!body.value) return
  const saved = await savePlaybook(body.value, selected.value)
  await load()
  const item = items.value.find(({ id }) => id === saved.id)
  if (item) await show(item)
  else editing.value = false
}

async function archive(): Promise<void> {
  if (!selected.value) return
  const id = selected.value.id
  await archivePlaybook(selected.value)
  await load()
  const item = items.value.find((entry) => entry.id === id)
  if (item) await show(item)
}

onMounted(() => run(load))
</script>

<template>
  <h2 class="mn-section-title">Playbooks</h2>
  <form class="actions" @submit.prevent="run(load)">
    <label>Search <input v-model="query" type="search" /></label>
    <button class="mn-btn" type="submit" :disabled="busy">Search</button>
    <button
      v-if="identity.canWrite"
      class="mn-btn"
      type="button"
      :disabled="busy"
      @click="newPlaybook"
    >
      New playbook
    </button>
  </form>
  <p v-if="error" class="mn-error" role="alert">{{ error }}</p>
  <ul class="library">
    <li v-for="item in items" :key="item.id">
      <button
        class="mn-btn"
        type="button"
        :disabled="busy"
        @click="run(() => show(item))"
      >
        {{ item.body.title }} ·
        {{ item.archived ? 'Archived' : 'Revision ' + item.revision }}
      </button>
    </li>
  </ul>
  <section v-if="editing && body" class="details">
    <h3>
      {{
        reviewing ? 'Review publication' : selected ? 'Edit playbook' : 'New playbook'
      }}
    </h3>
    <form @submit.prevent="review">
      <PlaybookContentEditor
        :key="String(reviewing)"
        v-model="body"
        :readonly="reviewing"
      />
      <PlaybookRevisionDiff
        v-if="reviewing && selected"
        :before="selected.body"
        :after="body"
      />
      <div class="actions">
        <button v-if="!reviewing" class="mn-btn" type="submit">Review changes</button>
        <button
          v-else
          class="mn-btn mn-btn--primary"
          type="button"
          :disabled="busy"
          @click="run(publish)"
        >
          Publish revision
        </button>
        <button
          v-if="reviewing"
          class="mn-btn"
          type="button"
          @click="reviewing = false"
        >
          Edit
        </button>
        <button class="mn-btn" type="button" @click="editing = false">Cancel</button>
      </div>
    </form>
  </section>
  <section v-else-if="selected" class="details">
    <h3>{{ selected.body.title }}</h3>
    <p v-if="selected.source_session_id">
      Source chat {{ selected.source_session_id }}
    </p>
    <p v-if="selected.last_verified_at">
      Revision {{ selected.last_verified_revision }} last verified
      {{ new Date(selected.last_verified_at).toLocaleString() }}
    </p>
    <p v-for="(problem, index) in selected.reference_problems" :key="index">
      <template v-if="problem">{{ problem }}</template>
    </p>
    <PlaybookContentEditor v-model="selected.body" readonly />
    <div v-if="identity.canWrite" class="actions">
      <button class="mn-btn" type="button" @click="edit(selected.body)">
        {{ selected.archived ? 'Review and republish' : 'Edit' }}
      </button>
      <button
        v-if="!selected.archived"
        class="mn-btn"
        type="button"
        :disabled="busy"
        @click="run(archive)"
      >
        Archive
      </button>
    </div>
    <label>
      Compare with an earlier revision
      <select v-model="compare">
        <option :value="undefined">Choose a revision</option>
        <option
          v-for="item in history.filter((row) => row.revision < selected!.revision)"
          :key="item.revision"
          :value="item"
        >
          Revision {{ item.revision }}
        </option>
      </select>
    </label>
    <template v-if="compare">
      <PlaybookRevisionDiff :before="compare.body" :after="selected.body" />
      <button
        v-if="identity.canWrite"
        class="mn-btn"
        type="button"
        @click="edit(compare.body)"
      >
        Review this revision for republishing
      </button>
    </template>
  </section>
</template>

<style scoped>
.actions,
.library {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.library {
  list-style: none;
  padding: 0;
}
.details {
  max-width: 55rem;
  margin-top: 16px;
}
.details .actions {
  margin: 12px 0;
}
</style>
