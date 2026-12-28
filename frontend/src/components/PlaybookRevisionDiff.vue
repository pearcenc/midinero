<script setup lang="ts">
import { computed } from 'vue'
import { PLAYBOOK_FIELDS, displayPlaybookField } from '@/api/playbooks'
import type { PlaybookBody, PlaybookReference } from '@/api/playbooks'

const props = defineProps<{ before: PlaybookBody; after: PlaybookBody }>()

function referenceKey(reference: PlaybookReference): string {
  return reference.kind === 'account'
    ? JSON.stringify(['account', reference.account_id, reference.generation ?? null])
    : JSON.stringify([
        'mcp_tool',
        reference.service_id,
        reference.tool,
        reference.revision,
      ])
}

const replacements = computed(() =>
  props.after.references
    .filter(
      (next) =>
        next.kind === 'account' &&
        props.before.references.some(
          (previous) =>
            previous.kind === 'account' &&
            previous.account_id === next.account_id &&
            previous.generation !== next.generation,
        ),
    )
    .flatMap((reference) =>
      reference.kind === 'account' ? [reference.account_id] : [],
    ),
)

const changes = computed(() =>
  PLAYBOOK_FIELDS.flatMap(([key, label]) => {
    const before = displayPlaybookField(props.before[key])
    const after = displayPlaybookField(props.after[key])
    const unchanged =
      key === 'references'
        ? JSON.stringify(props.before.references.map(referenceKey)) ===
          JSON.stringify(props.after.references.map(referenceKey))
        : before === after
    return unchanged ? [] : [{ key, label, before, after }]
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
        <dd v-if="change.key === 'references' && replacements.length">
          <p v-for="accountId in replacements" :key="accountId">
            The reference now points to a replacement account with ID {{ accountId }}.
          </p>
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
