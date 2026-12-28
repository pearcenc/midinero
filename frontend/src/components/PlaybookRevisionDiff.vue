<script setup lang="ts">
import { computed } from 'vue'
import { PLAYBOOK_FIELDS, displayPlaybookField } from '@/api/playbooks'
import type { PlaybookBody } from '@/api/playbooks'

const props = defineProps<{ before: PlaybookBody; after: PlaybookBody }>()
const changes = computed(() =>
  PLAYBOOK_FIELDS.flatMap(([key, label]) => {
    const before = displayPlaybookField(props.before[key])
    const after = displayPlaybookField(props.after[key])
    return before === after ? [] : [{ label, before, after }]
  }),
)
</script>

<template>
  <section aria-label="Revision changes">
    <p v-if="!changes.length">No content changes.</p>
    <dl v-else>
      <template v-for="change in changes" :key="change.label">
        <dt>{{ change.label }}</dt>
        <dd>
          <span>Before</span> <del>{{ change.before || 'Empty' }}</del>
        </dd>
        <dd>
          <span>After</span> <ins>{{ change.after || 'Empty' }}</ins>
        </dd>
      </template>
    </dl>
  </section>
</template>

<style scoped>
dt {
  font-weight: 600;
  margin-top: 8px;
}
dd {
  margin-left: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
dd span {
  font-weight: 600;
  margin-right: 4px;
}
</style>
