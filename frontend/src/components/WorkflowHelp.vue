<script setup lang="ts">
import { CircleHelp, X } from '@lucide/vue'
import { onBeforeUnmount, onMounted, ref, useId } from 'vue'
import { useWorkflowHelpStore } from '@/stores/workflowHelp'
import { WORKFLOW_HELP } from '@/utils/workflowHelp'
import type { HelpTopic } from '@/utils/workflowHelp'

const props = defineProps<{ topic: HelpTopic }>()
const preferences = useWorkflowHelpStore()
const dialog = ref<HTMLDialogElement | null>(null)
const trigger = ref<HTMLButtonElement | null>(null)
const showTip = ref(false)
const id = useId()
let active = true
function open(): void {
  showTip.value = false
  if (dialog.value && !dialog.value.open) dialog.value.showModal()
}
function trapTab(event: KeyboardEvent): void {
  const buttons = Array.from(
    dialog.value?.querySelectorAll<HTMLButtonElement>('button:not([disabled])') ?? [],
  )
  if (!buttons.length) return
  event.preventDefault()
  const current = buttons.indexOf(document.activeElement as HTMLButtonElement)
  const next = (current + (event.shiftKey ? -1 : 1) + buttons.length) % buttons.length
  buttons[next].focus()
}
function close(): void {
  if (dialog.value?.open) {
    dialog.value.close()
    if (active) trigger.value?.focus()
  }
}
async function dismiss(): Promise<void> {
  if (await preferences.dismiss(props.topic)) close()
}
onMounted(async () => {
  if (
    (await preferences.load()) &&
    active &&
    !preferences.dismissed.includes(props.topic)
  )
    open()
})
onBeforeUnmount(() => {
  active = false
  close()
})
</script>

<template>
  <span class="workflow-help">
    <button
      ref="trigger"
      type="button"
      class="mn-btn mn-btn--sm mn-btn--ghost"
      :data-test="`help-${topic}`"
      :data-help-ready="preferences.loaded"
      :aria-label="`Help: ${WORKFLOW_HELP[topic].title}`"
      aria-haspopup="dialog"
      :aria-controls="`${id}-dialog`"
      :aria-describedby="`${id}-tip`"
      @click="open"
      @focus="showTip = true"
      @blur="showTip = false"
      @mouseenter="showTip = true"
      @mouseleave="showTip = false"
      @keydown.esc.stop.prevent="showTip = false"
    >
      <CircleHelp :size="16" aria-hidden="true" />
    </button>
    <span
      :id="`${id}-tip`"
      class="workflow-tooltip"
      role="tooltip"
      :hidden="!showTip"
      >{{ WORKFLOW_HELP[topic].tooltip }}</span
    >
    <Teleport to="body">
      <dialog
        :id="`${id}-dialog`"
        ref="dialog"
        class="workflow-dialog mn-dialog"
        :aria-labelledby="`${id}-title`"
        :data-test="`help-dialog-${topic}`"
        @cancel.prevent="close"
        @keydown.tab="trapTab"
      >
        <header class="workflow-heading">
          <h2 :id="`${id}-title`" class="mn-section-title">
            {{ WORKFLOW_HELP[topic].title }}
          </h2>
          <button
            type="button"
            class="mn-btn mn-btn--sm mn-btn--ghost"
            aria-label="Close help"
            @click="close"
          >
            <X :size="16" aria-hidden="true" />
          </button>
        </header>
        <p>{{ WORKFLOW_HELP[topic].tooltip }}</p>
        <p>
          Schedules belong to bank accounts and help plan available cash. They are
          estimates or commitments, not a requirement to reconcile every purchase.
        </p>
        <h3>Direct bank payments</h3>
        <p>
          Record a payment when money actually leaves the bank. If that bank transaction
          is already imported, match it instead of recording a duplicate.
        </p>
        <h3>When skipping helps</h3>
        <ul>
          <li>
            <strong>Utility bill paid on a credit card:</strong> skip the overdue
            bank-schedule occurrence. Import the card charge so its balance can inform
            payoff forecasting. Do not record another bank withdrawal for the utility.
          </li>
          <li>
            <strong>Expense that never happened:</strong> skip that unused occurrence.
          </li>
          <li>
            <strong>Groceries bought in several trips:</strong> use a Budget Only bill
            for the allowance. Elapsed dates dismiss automatically without a payment;
            future amounts stay in Cash Flow and Budget. Label actual purchases in the
            ledger; no single transaction pays or reconciles the allowance.
          </li>
        </ul>
        <p>
          Future scheduled items remain useful for planning. Skipping advances the
          chosen occurrence(s); it does not erase actual spending, create a card charge,
          or change a card balance.
        </p>
        <h3>Card payoff assumptions</h3>
        <p>
          The projection assumes full payoff of the known card balance and depends on
          imported balances and payment dates. Keep imports current. It does not predict
          unlimited future card spending or automatically deduct a payoff from a
          particular bank account.
        </p>
        <p
          v-if="preferences.error"
          role="alert"
          class="mn-error"
          data-test="help-error"
        >
          {{ preferences.error }}
        </p>
        <footer class="mn-dialog-actions">
          <button
            type="button"
            class="mn-btn"
            :data-test="`help-close-${topic}`"
            @click="close"
          >
            Close
          </button>
          <button
            type="button"
            class="mn-btn mn-btn--primary"
            :disabled="preferences.saving"
            :data-test="`help-dismiss-${topic}`"
            @click="dismiss"
          >
            {{ preferences.saving ? 'Saving…' : "Don't show automatically again" }}
          </button>
        </footer>
        <p class="workflow-note">
          You can always reopen this help with the question-mark button.
        </p>
      </dialog>
    </Teleport>
  </span>
</template>

<style scoped>
.workflow-help {
  position: relative;
  display: inline-flex;
  margin-left: auto;
}
.workflow-tooltip {
  pointer-events: none;
  position: absolute;
  z-index: 10;
  top: 100%;
  right: 0;
  width: 280px;
  max-width: 80vw;
  padding: 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  color: var(--color-text);
  font-size: 12px;
  box-shadow: 0 2px 8px #0002;
}
.workflow-dialog {
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  color: var(--color-text);
  width: min(640px, calc(100vw - 32px));
  max-width: 640px;
  max-height: calc(100dvh - 48px);
  overflow: auto;
  font-size: 14px;
  line-height: 1.5;
}
.workflow-dialog::backdrop {
  background: #0006;
}
.workflow-heading {
  display: flex;
  align-items: start;
  justify-content: space-between;
  gap: 12px;
}
.workflow-dialog h3 {
  font-size: 14px;
  margin: 16px 0 4px;
}
.workflow-dialog p {
  margin: 8px 0;
}
.workflow-dialog li {
  margin-bottom: 8px;
}
.workflow-note {
  font-size: 12px;
  color: var(--color-text-muted);
}
</style>
