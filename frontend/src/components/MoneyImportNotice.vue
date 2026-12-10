<script setup lang="ts">
import type { MoneyImportStatus } from '@/api/types'

defineProps<{ status: MoneyImportStatus }>()
</script>

<template>
  <section v-if="status.imported" class="mn-card" data-test="money-import-done">
    <h2 class="mn-section-title">Import MS Money — done</h2>
    <p>
      Imported {{ status.filename ?? 'an unknown file (earlier import)'
      }}<template v-if="status.imported_at">
        on {{ new Date(status.imported_at).toLocaleString() }}</template
      >.
    </p>
    <p>To import again, start a new database.</p>
    <details v-if="status.summary" data-test="money-stored-summary">
      <summary>View import summary</summary>
      <p>
        {{ status.summary.created_count }} recurring schedules and
        {{ status.summary.ledger_entries_inserted }} ledger entries imported.
      </p>
      <ul>
        <li v-for="account in status.summary.accounts" :key="account.account_id">
          {{ account.money_account }}: {{ account.created_count }} schedules,
          {{ account.ledger_inserted_count }} ledger entries
        </li>
      </ul>
    </details>
    <p v-else>The detailed summary is unavailable for this earlier import.</p>
  </section>
</template>
