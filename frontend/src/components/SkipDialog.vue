<script setup lang="ts">
/**
 * Skip dialog — how the grid handles an occurrence the operator does not want
 * to record in the ledger. Two choices: skip just the earliest unrecorded
 * occurrence, or skip every overdue one, then advance the series' pointer.
 */
import WorkflowHelp from '@/components/WorkflowHelp.vue'
import { SKIP_TOOLTIP } from '@/utils/workflowHelp'
import { computed, ref, watch } from 'vue'

import type { RecurringGridRow } from '@/api/types'
import type { RecurringSkipMode } from '@/api/recurring'

const props = defineProps<{
  open: boolean
  row: RecurringGridRow
}>()

const emit = defineEmits<{
  (e: 'update:open', open: boolean): void
  (e: 'skip', mode: RecurringSkipMode): void
}>()

const mode = ref<RecurringSkipMode>('earliest')

const hasOverdue = computed(() => props.row.overdue_days > 0)

const overdueHint = computed(() =>
  hasOverdue.value
    ? 'marks every unrecorded occurrence due before today'
    : 'none are overdue right now',
)

watch(
  () => props.open,
  (open) => {
    if (open) mode.value = 'earliest'
  },
)
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="mn-overlay"
      data-test="skip-dialog"
      @mousedown.self="emit('update:open', false)"
    >
      <div class="mn-dialog">
        <div class="skip-heading">
          <h2 class="mn-section-title">Skip — {{ row.payee }}</h2>
          <WorkflowHelp topic="skip" />
        </div>
        <p class="mn-dialog-body">
          Advance the selected occurrence(s) and remove their scheduled forecast impact
          without recording a bank payment. Actual spending stays in the ledger, and
          future occurrences remain scheduled.
        </p>

        <div class="options">
          <label class="option" data-test="skip-earliest">
            <input v-model="mode" type="radio" value="earliest" />
            <span>Skip the earliest unrecorded occurrence</span>
          </label>
          <label class="option" data-test="skip-overdue">
            <input
              v-model="mode"
              type="radio"
              value="overdue"
              :disabled="!hasOverdue"
            />
            <span>
              Skip all overdue occurrences
              <span class="hint">({{ overdueHint }})</span>
            </span>
          </label>
        </div>

        <footer class="mn-dialog-actions">
          <button
            type="button"
            class="mn-btn"
            data-test="skip-cancel"
            @click="emit('update:open', false)"
          >
            Cancel
          </button>
          <button
            type="button"
            class="mn-btn mn-btn--primary"
            data-test="skip-confirm"
            :title="SKIP_TOOLTIP"
            :aria-description="SKIP_TOOLTIP"
            @click="emit('skip', mode)"
          >
            Skip
          </button>
        </footer>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.skip-heading {
  display: flex;
  align-items: start;
  gap: 12px;
}
.options {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-bottom: 18px;
}
.option {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  font-size: 14px;
  cursor: pointer;
}
.option input {
  margin-top: 3px;
}
.option:has(input:disabled) {
  opacity: 0.55;
  cursor: not-allowed;
}
.hint {
  color: var(--color-text-muted);
  font-size: 12px;
}
</style>
