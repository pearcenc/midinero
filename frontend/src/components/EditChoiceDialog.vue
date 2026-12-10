<script setup lang="ts">
/**
 * The Bills grid's Edit chooser (#0320): edit the whole series, or give
 * individual upcoming occurrences their own amounts.
 */
import { CalendarRange, Repeat } from '@lucide/vue'

import type { RecurringGridRow } from '@/api/types'

export type EditChoice = 'series' | 'occurrences' | 'transfer'

defineProps<{
  open: boolean
  row: RecurringGridRow
}>()

const emit = defineEmits<{
  (e: 'update:open', open: boolean): void
  (e: 'choose', choice: EditChoice): void
}>()
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="mn-overlay"
      data-test="edit-choice-dialog"
      @mousedown.self="emit('update:open', false)"
    >
      <div class="mn-dialog choice-dialog">
        <header class="mn-dialog-header">
          <h2 class="mn-section-title mn-section-title--flush">
            Edit — {{ row.payee }}
          </h2>
          <button
            type="button"
            class="mn-dialog-close"
            aria-label="Close"
            data-test="edit-choice-close"
            @click="emit('update:open', false)"
          >
            &times;
          </button>
        </header>

        <div class="choices">
          <button
            type="button"
            class="choice"
            data-test="edit-series"
            @click="emit('choose', 'series')"
          >
            <Repeat :size="16" aria-hidden="true" />
            <span class="choice-text">
              <span class="choice-title">Edit series</span>
              <span class="choice-hint">
                {{
                  row.to_account_id != null
                    ? 'From and To accounts, amount, next date and frequency for every occurrence.'
                    : 'Payee, account, amount, label, next date and frequency for every occurrence.'
                }}
              </span>
            </span>
          </button>
          <button
            type="button"
            class="choice"
            data-test="edit-occurrences"
            @click="emit('choose', 'occurrences')"
          >
            <CalendarRange :size="16" aria-hidden="true" />
            <span class="choice-text">
              <span class="choice-title">Edit individual occurrences</span>
              <span class="choice-hint">
                Give one or more upcoming dates their own amount.
              </span>
            </span>
          </button>
          <button
            v-if="row.kind === 'bill' && row.to_account_id == null"
            type="button"
            class="choice"
            data-test="convert-transfer"
            @click="emit('choose', 'transfer')"
          >
            <Repeat :size="16" aria-hidden="true" />
            <span class="choice-text"
              ><span class="choice-title">Convert to transfer</span
              ><span class="choice-hint"
                >Move money between your accounts on this schedule.</span
              ></span
            >
          </button>
        </div>

        <footer class="mn-dialog-actions">
          <button
            type="button"
            class="mn-btn"
            data-test="edit-choice-cancel"
            @click="emit('update:open', false)"
          >
            Cancel
          </button>
        </footer>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.choice-dialog {
  max-width: 420px;
}
.choices {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.choice {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-bg);
  color: var(--color-text);
  text-align: left;
  cursor: pointer;
}
.choice:hover,
.choice:focus-visible {
  border-color: var(--color-primary);
}
.choice-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.choice-title {
  font-weight: 600;
  font-size: 14px;
}
.choice-hint {
  font-size: 12px;
  color: var(--color-text-muted);
}
</style>
