<script setup lang="ts">
/**
 * ChatSubTurnBubble (#0053)
 *
 * One step of the agent's multi-turn working trail, rendered beneath the
 * assistant reply as a small, muted, bordered step card. Collapsed by default,
 * click-to-expand to reveal the full sub-turn detail. Deliberately reads as a
 * working note — never as the actual answer.
 */
import { ChevronDown, ChevronRight } from '@lucide/vue'
import type { SubTurn } from '@/api/types'

defineProps<{
  /** The sub-turn to render. */
  subturn: SubTurn
  /** 1-based step position within the turn (for the "①" prefix). */
  index: number
}>()

defineEmits<{
  /** Toggle between collapsed and expanded detail. */
  toggle: []
}>()

const hasArguments = (args: SubTurn['args']): boolean =>
  args !== undefined && Object.keys(args).length > 0
</script>

<template>
  <div
    class="subturn-bubble"
    :class="{ 'subturn-bubble--expanded': subturn.expanded }"
    data-test="subturn-bubble"
  >
    <button
      class="subturn-header"
      type="button"
      :aria-expanded="subturn.expanded"
      data-test="subturn-header"
      @click="$emit('toggle')"
    >
      <span class="subturn-chevron" aria-hidden="true">
        <ChevronRight v-if="!subturn.expanded" :size="12" />
        <ChevronDown v-else :size="12" />
      </span>
      <span class="subturn-index" aria-hidden="true">{{ index }}</span>
      <span class="subturn-title" data-test="subturn-title">{{ subturn.title }}</span>
      <span
        v-if="subturn.summary && !subturn.expanded"
        class="subturn-summary"
        data-test="subturn-summary"
      >
        {{ subturn.summary }}
      </span>
    </button>
    <div v-if="subturn.expanded" class="subturn-detail" data-test="subturn-detail">
      <p v-if="subturn.text" class="subturn-detail-text" data-test="subturn-live-text">
        {{ subturn.text }}
      </p>
      <pre
        v-if="hasArguments(subturn.args)"
        class="subturn-detail-args"
        data-test="subturn-arguments"
        >{{ JSON.stringify(subturn.args, null, 2) }}</pre>
      <p v-if="subturn.summary" class="subturn-detail-outcome">
        Outcome: {{ subturn.summary }}
      </p>
      <p v-else-if="!subturn.text" class="subturn-detail-outcome">
        Outcome: in progress…
      </p>
    </div>
  </div>
</template>

<style scoped>
.subturn-bubble {
  display: inline-flex;
  max-width: 100%;
  box-sizing: border-box;
  margin-top: 8px;
  font-size: 12px;
  line-height: 1.4;
  color: var(--color-text-muted);
  background: var(--color-bg);
  border: 1px solid var(--color-border);
  border-radius: 999px;
  text-align: left;
  transition:
    border-color 120ms ease,
    color 120ms ease;
}
.subturn-bubble--expanded {
  display: flex;
  flex-direction: column;
  width: 100%;
  border-radius: var(--radius-md);
}
.subturn-bubble:has(.subturn-header:hover) {
  border-color: var(--color-primary);
  color: var(--color-text);
}
.subturn-header {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  min-width: 0;
  padding: 3px 10px;
  font: inherit;
  color: inherit;
  background: transparent;
  border: 0;
  cursor: pointer;
  text-align: left;
}
.subturn-bubble--expanded .subturn-header {
  padding: 7px 10px;
  border-bottom: 1px solid var(--color-border);
}
.subturn-chevron {
  display: inline-flex;
  align-items: center;
  flex-shrink: 0;
  color: var(--color-text-muted);
}
.subturn-index {
  flex-shrink: 0;
  font-variant-numeric: tabular-nums;
  color: var(--color-text-muted);
}
.subturn-title {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.subturn-bubble--expanded .subturn-title {
  white-space: normal;
  overflow-wrap: anywhere;
}
.subturn-summary {
  flex-shrink: 0;
  max-width: 18ch;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.subturn-detail {
  padding: 8px 10px;
  font-size: 12px;
  color: var(--color-text-muted);
  background: var(--color-surface);
  border-radius: 0 0 var(--radius-md) var(--radius-md);
}
.subturn-detail-outcome {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
}
.subturn-detail-text {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 12px;
  color: var(--color-text);
}
.subturn-detail-args {
  margin: 4px 0;
  padding: 6px 8px;
  overflow-x: auto;
  white-space: pre-wrap;
  word-break: break-word;
  font: 11px/1.4 var(--font-mono);
  color: var(--color-text);
  background: var(--color-bg);
  border-radius: var(--radius-sm);
}
</style>
