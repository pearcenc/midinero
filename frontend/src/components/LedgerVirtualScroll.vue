<script setup lang="ts">
import { Check, FileDown, FilePen, Landmark, Pencil } from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import type { LedgerEntry } from '@/api/types'
import { formatMoney, parseAmount } from '@/utils/money'
import { isNearTop, PROGRESSIVE_LOAD_THRESHOLD } from '@/utils/progressiveScroll'
import LabelPill from '@/components/LabelPill.vue'
import GridCells from '@/components/grid/GridCells'
import GridColumnChooser from '@/components/grid/GridColumnChooser.vue'
import GridHeaderCells from '@/components/grid/GridHeaderCells.vue'
import { useGridColumns } from '@/components/grid/useGridColumns'
import { useIdentityStore } from '@/stores/identity'
import type { GridColumnDef } from '@/utils/gridColumns'

// Proposed schedule and manual matches share a comparison row; accepted
// matches return to a base row. Variable heights and striping follow the
// rendered descriptors, including manual candidates folded into comparisons.

const props = defineProps<{
  entries: LedgerEntry[]
  loading: boolean
  selectedId?: number | null
  footerTotal?: string | null
  selectedIds?: number[]
  /** Increment to scroll the list to the bottom (the most recent entries). */
  scrollKey?: number
}>()

// Reconciliation and bulk labelling change financial records, so those actions
// are absent for a read-only viewer (#0188). Row selection stays: it only
// highlights, and the count is informational.
const identity = useIdentityStore()

const emit = defineEmits<{
  /** Scrolled near the older edge (top) of the loaded window. */
  (e: 'load-previous'): void
  (e: 'select', entry: LedgerEntry): void
  (e: 'accept', entry: LedgerEntry): void
  /** Undo an accepted schedule match (#0428). */
  (e: 'unmatch', entry: LedgerEntry): void
  /** Open the reconciliation screen via the super row's "Change" button. */
  (e: 'change', entry: LedgerEntry): void
  /** Open the reconciliation screen via an unmatched row's "Match to bill". */
  (e: 'match', entry: LedgerEntry): void
  /** Accept a proposed manual-entry match (issue #0035). */
  (e: 'manual-accept', entry: LedgerEntry): void
  /** Unmatch a proposed manual-entry match, keeping both rows (issue #0035). */
  (e: 'manual-unmatch', entry: LedgerEntry): void
  (e: 'toggle-selection', entryId: number): void
  (e: 'set-label'): void
  (e: 'edit-label', entry: LedgerEntry): void
}>()

const ROW_H = 36
const SUPER_H = 66
const OVERSCAN = 6

/**
 * The ledger's columns (#0436). Header, base rows and comparison rows all take
 * their tracks from this one list, so they line up at any width and scroll
 * sideways together when the columns are wider than the frame.
 */
const COLUMNS: GridColumnDef[] = [
  { id: 'select', label: '', width: 24, minWidth: 24, fixed: 'start' },
  { id: 'date', label: 'Date', width: 84, minWidth: 72, flex: 1 },
  { id: 'label', label: 'Label', width: 90, minWidth: 56, flex: 1 },
  { id: 'payee', label: 'Payee / Memo', width: 160, minWidth: 80, flex: 1 },
  { id: 'check', label: 'Check', width: 52, minWidth: 40 },
  { id: 'amount', label: 'Amount', width: 100, minWidth: 64, align: 'end' },
  { id: 'source', label: 'Source', width: 170, minWidth: 60, flex: 1 },
  { id: 'balance', label: 'Balance', width: 120, minWidth: 64, align: 'end' },
]
const grid = useGridColumns('ledger', COLUMNS, { gap: 8, padding: 24 })
const { columns, tracks, minWidth, rowStyle } = grid

const selectedIdSet = computed(() => new Set(props.selectedIds ?? []))

interface Row {
  type: 'base' | 'super'
  entry: LedgerEntry
  height: number
}

const container = ref<HTMLElement | null>(null)
const scrollTop = ref(0)
const viewH = ref(0)

// Both proposal types share a comparison row. A manual candidate is already
// shown in that comparison, so omit its separate row while the proposal exists.
const rows = computed<Row[]>(() => {
  const pairedManualIds = new Set(
    props.entries
      .filter((entry) => entry.manual_match?.status === 'proposed')
      .map((entry) => entry.manual_match?.manual_entry_id),
  )
  const out: Row[] = []
  for (const entry of props.entries) {
    if (pairedManualIds.has(entry.id)) continue
    const proposed =
      entry.reconciliation?.status === 'proposed' ||
      entry.manual_match?.status === 'proposed'
    out.push({
      type: proposed ? 'super' : 'base',
      entry,
      height: proposed ? SUPER_H : ROW_H,
    })
  }
  return out
})

// Cumulative top offsets; `offsets[i]` is the top of row i, `offsets[n]` total.
const offsets = computed(() => {
  const arr = new Array<number>(rows.value.length + 1).fill(0)
  for (let i = 0; i < rows.value.length; i++) {
    arr[i + 1] = arr[i] + rows.value[i].height
  }
  return arr
})

const totalHeight = computed(() => offsets.value[rows.value.length])

function measure() {
  const el = container.value
  if (!el) {
    viewH.value = 0
    return
  }
  scrollTop.value = el.scrollTop
  viewH.value = el.clientHeight
}

function onScroll() {
  const el = container.value
  if (!el) return
  measure()
  // Near the older edge (top) -> request the previous (older) batch. The
  // ledger opens at the newest rows and only ever pages older history, so
  // there is nothing to load toward the (newer) bottom.
  if (isNearTop(el, PROGRESSIVE_LOAD_THRESHOLD)) {
    emit('load-previous')
  }
}

const startIndex = computed(() => {
  let i = 0
  while (i < rows.value.length && offsets.value[i + 1] <= scrollTop.value) i++
  return Math.max(0, i - OVERSCAN)
})

const endIndex = computed(() => {
  const endY = scrollTop.value + viewH.value
  let i = startIndex.value
  while (i < rows.value.length && offsets.value[i] < endY + OVERSCAN * ROW_H) i++
  return Math.min(rows.value.length, i + OVERSCAN)
})

const visible = computed(() => {
  const out: { row: Row; idx: number; top: number }[] = []
  for (let idx = startIndex.value; idx < endIndex.value; idx++) {
    out.push({ row: rows.value[idx], idx, top: offsets.value[idx] })
  }
  return out
})

const sourceLabel: Record<string, string> = {
  manual: 'Manual',
  imported: 'Imported',
  imported_edited: 'Edited since import',
  money_imported: 'From Money',
  money_imported_edited: 'Edited since import',
}

function sourceIcon(status: string) {
  if (status === 'imported_edited') return FilePen
  if (status === 'imported') return FileDown
  if (status === 'money_imported') return Landmark
  if (status === 'money_imported_edited') return FilePen
  return Pencil
}

function sourceTooltip(entry: LedgerEntry): string {
  if (entry.status === 'imported_edited' || entry.status === 'money_imported_edited') {
    // Keep the literal "original" prefix: the edited-source test asserts the
    // title contains "original".
    return `original: ${originalsSummary(entry)}`
  }
  return sourceLabel[entry.status] ?? entry.status
}

function originalsSummary(entry: LedgerEntry): string {
  return [
    entry.original_date ?? '',
    entry.original_amount ?? '',
    entry.original_payee ?? '',
    entry.original_memo ?? '',
    entry.original_check_num ?? '',
    entry.original_fitid ?? '',
  ].join(' · ')
}

// Full text for tooltips on truncated payee/memo cells.
function payeeTitle(entry: LedgerEntry): string {
  return entry.memo ? `${entry.payee} — ${entry.memo}` : entry.payee
}

onMounted(() => {
  measure()
  requestBottomSnap()
})

/**
 * Bottom-snap mechanism.
 *
 * The virtualized container is a flex child (`flex: 1; min-height: 0`) whose
 * `.lv-spacer` height is driven by an inline `totalHeight` computed from the
 * rows. Because rows (and therefore the container's real scroll/client height)
 * only finish laying out after a render pass, a single one-shot `scrollTop =
 * scrollHeight` can run before that layout settles and get clamped to a stale,
 * short height — leaving the view partway up instead of at the newest rows.
 *
 * Instead we snap to the bottom and keep re-snapping on the next animation
 * frame until the position is stable: we stop only once the content height has
 * stopped growing AND the container is actually pinned to the true bottom. The
 * re-snap count is bounded so a pathological container cannot loop forever.
 * jsdom has no requestAnimationFrame, so we fall back to a macrotask to keep
 * the same scheduling shape (and the same deterministic unit-test result).
 */
const MAX_SNAPS = 12

let bottomSnapFrame: number | null = null

const requestFrame = (cb: () => void): number => {
  if (typeof requestAnimationFrame === 'function') {
    return requestAnimationFrame(cb)
  }
  return window.setTimeout(cb, 16)
}

const cancelFrame = (id: number | null) => {
  if (id == null) return
  if (typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(id)
  } else {
    window.clearTimeout(id)
  }
}

function cancelBottomSnap() {
  cancelFrame(bottomSnapFrame)
  bottomSnapFrame = null
}

async function snapToBottom(remaining = MAX_SNAPS): Promise<void> {
  cancelBottomSnap()
  const el = container.value
  if (!el || el.clientHeight <= 0) {
    // Container not laid out yet (e.g. the very first mount); retry after the
    // next render pass so we never snap against a height of zero.
    if (remaining > 0) {
      await nextTick()
      return snapToBottom(remaining - 1)
    }
    return
  }
  el.scrollTop = el.scrollHeight
  measure()
  const contentHeight = el.scrollHeight
  bottomSnapFrame = requestFrame(() => {
    bottomSnapFrame = null
    const now = container.value
    if (!now) return
    // Re-snap while the layout is still settling: either the content height
    // grew from under us, or the container's final height shrank the viewport
    // so we are no longer pinned to the bottom.
    const noLongerAtBottom = now.scrollTop + now.clientHeight < now.scrollHeight - 1
    if ((now.scrollHeight !== contentHeight || noLongerAtBottom) && remaining > 1) {
      void snapToBottom(remaining - 1)
    }
  })
}

function requestBottomSnap() {
  void snapToBottom()
}

// Scroll to the newest entries both on mount and whenever the parent asks
// (scrollKey increments, e.g. after the ledger finishes loading or on account
// switch). The component re-issues the snap itself and re-aligns as layout
// settles, so the jump lands at the true bottom rather than partway.
watch(
  () => props.scrollKey,
  () => {
    if (props.scrollKey == null) return
    void nextTick().then(() => requestBottomSnap())
  },
)

// Keep the visual position stable across a PREPEND.
//
// When older rows are loaded above the window, every existing row would shift
// down by the height of the prepended rows. We mirror that shift in scrollTop
// so the same rows stay put and the older rows appear as if they were always
// hidden in the top overflow area.
//
// We detect a prepend by keeping an "anchor" — the first base row of the
// previous render. If that same row is still in the list (just shifted to a
// higher index), the change was a prepend, not a replace/account switch, so we
// compensate by its new cumulative offset. (A replace — first load or account
// switch — leaves the old anchor absent and is instead positioned by the
// parent's bottom-snap via scrollKey.)
//
// Three things keep this correct where the old attempt jumped:
//  - `overflow-anchor: none` on the container disables the browser's own CSS
//    scroll anchoring, so our single manual adjustment is the only one and can
//    never double-count against it (the old code doubled with it and jumped).
//  - Reading `scrollHeight` forces layout so the spacer already includes the
//    new rows BEFORE we bump scrollTop; otherwise the browser clamps the bump
//    to the still-stale, shorter scroll range and the view jumps.
//  - `measure()` immediately re-syncs the reactive scrollTop ref, so the
//    virtual window recomputes from the corrected position in the same pass
//    instead of from a stale value.
let anchorEntryId: number | null = null
watch(
  rows,
  () => {
    const firstBase = rows.value.find((r) => r.type === 'base')
    const newFirstId = firstBase ? firstBase.entry.id : null

    if (anchorEntryId != null && newFirstId != null) {
      const idx = rows.value.findIndex(
        (r) => r.type === 'base' && r.entry.id === anchorEntryId,
      )
      if (idx > 0) {
        const el = container.value
        if (!el) return
        void el.scrollHeight // force layout so the spacer height includes the new rows
        el.scrollTop += offsets.value[idx]
        measure()
      }
    }
    anchorEntryId = newFirstId
  },
  { flush: 'post', immediate: true },
)

onBeforeUnmount(cancelBottomSnap)
</script>

<template>
  <div class="lv-table" data-test="lv-table">
    <div
      ref="container"
      class="lv-container"
      data-test="lv-container"
      @scroll="onScroll"
    >
      <div class="lv-header" data-test="lv-header" :style="rowStyle">
        <GridHeaderCells :grid="grid" tag="span">
          <template #amount><span class="num">Amount</span></template>
          <template #source><span class="source">Source</span></template>
          <template #balance><span class="num">Balance</span></template>
        </GridHeaderCells>
      </div>

      <div
        class="lv-spacer"
        :style="{ height: totalHeight + 'px', minWidth: minWidth + 'px' }"
      >
        <template
          v-for="cell in visible"
          :key="`${cell.row.type}-${cell.row.entry.id}`"
        >
          <!-- Base ledger row -->
          <div
            v-if="cell.row.type === 'base'"
            class="lv-row"
            :class="{
              selected: cell.row.entry.id === selectedId,
              'lv-row--alt': cell.idx % 2 === 0,
            }"
            :style="{
              transform: `translateY(${cell.top}px)`,
              height: cell.row.height + 'px',
              gridTemplateColumns: tracks,
            }"
            :data-status="cell.row.entry.status"
            :data-test="`lv-row-${cell.row.entry.id}`"
            @click="emit('select', cell.row.entry)"
          >
            <GridCells :columns="columns">
              <template #select>
                <input
                  type="checkbox"
                  :aria-label="`Select ${cell.row.entry.payee}`"
                  :checked="selectedIdSet.has(cell.row.entry.id)"
                  :data-test="`select-entry-${cell.row.entry.id}`"
                  @click.stop
                  @change="emit('toggle-selection', cell.row.entry.id)"
                />
              </template>
              <template #date>
                <span class="date">{{ cell.row.entry.date }}</span>
              </template>
              <template #label>
                <span class="label-cell" data-test="entry-label">
                  <button
                    v-if="identity.canWrite"
                    type="button"
                    class="label-edit"
                    :aria-label="`Change label for ${cell.row.entry.payee}`"
                    :data-test="`edit-label-${cell.row.entry.id}`"
                    @click.stop="emit('edit-label', cell.row.entry)"
                  >
                    <LabelPill
                      v-if="cell.row.entry.label"
                      :name="cell.row.entry.label.name"
                      :color="cell.row.entry.label.color"
                    />
                    <span v-else>No label</span>
                  </button>
                  <LabelPill
                    v-else-if="cell.row.entry.label"
                    :name="cell.row.entry.label.name"
                    :color="cell.row.entry.label.color"
                  />
                </span>
              </template>
              <template #payee>
                <span class="payee" :title="payeeTitle(cell.row.entry)">
                  {{ cell.row.entry.payee }}
                  <span
                    v-if="cell.row.entry.memo"
                    class="memo"
                    :title="cell.row.entry.memo"
                  >
                    {{ cell.row.entry.memo }}
                  </span>
                </span>
              </template>
              <template #check>
                <span class="check">{{ cell.row.entry.check_num ?? '' }}</span>
              </template>
              <template #amount>
                <span class="num">{{
                  formatMoney(parseAmount(cell.row.entry.amount))
                }}</span>
              </template>
              <template #source>
                <span
                  class="source"
                  :class="{
                    edited:
                      cell.row.entry.status === 'imported_edited' ||
                      cell.row.entry.status === 'money_imported_edited',
                  }"
                  :title="sourceTooltip(cell.row.entry)"
                  :aria-label="
                    sourceLabel[cell.row.entry.status] ?? cell.row.entry.status
                  "
                >
                  <component
                    :is="sourceIcon(cell.row.entry.status)"
                    :size="14"
                    aria-hidden="true"
                    class="source-icon"
                  />
                  <span
                    v-if="cell.row.entry.match_state === 'matched'"
                    class="matched"
                    data-test="matched"
                    title="Matched to a scheduled bill/deposit"
                  >
                    <Check :size="12" aria-hidden="true" /> matched
                  </span>
                  <button
                    v-if="
                      identity.canWrite &&
                      cell.row.entry.match_state === 'matched' &&
                      cell.row.entry.reconciliation?.status === 'accepted'
                    "
                    class="mn-btn mn-btn--sm mn-btn--pill mn-btn--ghost"
                    data-test="unmatch"
                    :title="`Undo the match to ${cell.row.entry.reconciliation.series_payee} due ${cell.row.entry.reconciliation.due_date}`"
                    @click.stop="emit('unmatch', cell.row.entry)"
                  >
                    Unmatch
                  </button>
                  <span
                    v-else-if="cell.row.entry.manual_match?.status === 'accepted'"
                    class="matched"
                    data-test="matched-manual"
                    title="Matched to a manually-entered transaction (issue #0035)"
                  >
                    <Check :size="12" aria-hidden="true" /> matched (manual)
                  </span>
                  <button
                    v-else-if="
                      identity.canWrite &&
                      cell.row.entry.match_state === 'can_match' &&
                      !cell.row.entry.reconciliation
                    "
                    class="mn-btn mn-btn--sm mn-btn--pill mn-btn--primary-outline"
                    data-test="match-bill"
                    @click.stop="emit('match', cell.row.entry)"
                  >
                    Match to bill
                  </button>
                </span>
              </template>
              <template #balance>
                <span class="num">{{
                  formatMoney(parseAmount(cell.row.entry.running_balance))
                }}</span>
              </template>
            </GridCells>
          </div>

          <!-- A single comparison row shows the bank entry and its proposed
               schedule or manual match, with the matching workflow's actions. -->
          <div
            v-else
            class="lv-super"
            :class="{ 'lv-row--alt': cell.idx % 2 === 0 }"
            :style="{
              transform: `translateY(${cell.top}px)`,
              height: cell.row.height + 'px',
              gridTemplateColumns: tracks,
            }"
            :data-test="`super-row-${cell.row.entry.id}`"
          >
            <input
              type="checkbox"
              class="super-select"
              :aria-label="`Select ${cell.row.entry.payee}`"
              :checked="selectedIdSet.has(cell.row.entry.id)"
              :data-test="`select-entry-${cell.row.entry.id}`"
              @click.stop
              @change="emit('toggle-selection', cell.row.entry.id)"
            />
            <div class="super-body">
              <div class="super-cols">
                <div class="super-bank">
                  <span class="super-label">Bank</span>
                  <span class="super-payee" :title="cell.row.entry.payee">
                    {{ cell.row.entry.payee }}
                  </span>
                  <span class="super-amount">
                    {{ formatMoney(parseAmount(cell.row.entry.amount)) }}
                    &middot; {{ cell.row.entry.date }}
                  </span>
                </div>
                <div
                  v-if="cell.row.entry.manual_match?.status === 'proposed'"
                  class="super-sched"
                  data-test="manual-match-proposed"
                >
                  <span class="super-label">Manual entry</span>
                  <span
                    class="super-payee"
                    :title="cell.row.entry.manual_match.manual_payee ?? undefined"
                  >
                    {{ cell.row.entry.manual_match.manual_payee }}
                  </span>
                  <span class="super-amount">
                    {{
                      formatMoney(
                        parseAmount(cell.row.entry.manual_match.manual_amount ?? '0'),
                      )
                    }}
                    &middot; {{ cell.row.entry.manual_match.manual_date }}
                  </span>
                </div>
                <div v-else class="super-sched">
                  <span class="super-label">Schedule</span>
                  <span
                    class="super-payee"
                    :title="cell.row.entry.reconciliation?.series_payee"
                  >
                    {{ cell.row.entry.reconciliation?.series_payee }}
                  </span>
                  <span class="super-amount">
                    {{
                      formatMoney(
                        parseAmount(
                          cell.row.entry.reconciliation?.scheduled_amount ?? '0',
                        ),
                      )
                    }}
                    &middot; due {{ cell.row.entry.reconciliation?.due_date }}
                  </span>
                </div>
              </div>
              <div v-if="identity.canWrite" class="super-actions">
                <button
                  class="mn-btn mn-btn--sm mn-btn--primary"
                  :data-test="
                    cell.row.entry.manual_match?.status === 'proposed'
                      ? 'manual-accept'
                      : 'accept'
                  "
                  @click.stop="
                    cell.row.entry.manual_match?.status === 'proposed'
                      ? emit('manual-accept', cell.row.entry)
                      : emit('accept', cell.row.entry)
                  "
                >
                  <Check :size="14" aria-hidden="true" /> Accept
                </button>
                <button
                  class="mn-btn mn-btn--sm mn-btn--ghost"
                  :data-test="
                    cell.row.entry.manual_match?.status === 'proposed'
                      ? 'manual-unmatch'
                      : 'change'
                  "
                  @click.stop="
                    cell.row.entry.manual_match?.status === 'proposed'
                      ? emit('manual-unmatch', cell.row.entry)
                      : emit('change', cell.row.entry)
                  "
                >
                  {{
                    cell.row.entry.manual_match?.status === 'proposed'
                      ? 'Unmatch'
                      : 'Change'
                  }}
                </button>
              </div>
            </div>
          </div>
        </template>
      </div>

      <div v-if="loading" class="lv-loading" data-test="lv-loading">Loading…</div>
    </div>
    <GridColumnChooser :grid="grid" />

    <div class="lv-footer">
      <div class="lv-footer-actions">
        <button
          v-if="identity.canWrite && selectedIdSet.size"
          type="button"
          class="mn-btn mn-btn--sm mn-btn--primary"
          data-test="set-label"
          @click="emit('set-label')"
        >
          Set label
        </button>
        <span v-if="selectedIdSet.size" data-test="selected-count">
          {{ selectedIdSet.size }} selected
        </span>
      </div>
      <span class="lv-total-value" data-test="lv-total">
        {{ formatMoney(parseAmount(footerTotal ?? '0')) }}
      </span>
    </div>
  </div>
</template>

<style scoped>
.lv-table {
  position: relative;
  display: flex;
  flex-direction: column;
  height: 100%;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  overflow: hidden;
}
/* Scrolls both ways: rows vertically (virtualized), and the header and rows
   together sideways when the columns are wider than the frame (#0436). */
.lv-container {
  position: relative;
  flex: 1;
  min-height: 0;
  overflow: auto;
  /* Disable native CSS scroll anchoring: when older rows are prepended the
     browser would otherwise auto-adjust scrollTop, which doubles with the
     component's own manual prepend compensation and makes the view jump. With
     anchoring off, our single read-modify-write in the prepend watcher is the
     only adjustment. (Safari never anchors anyway, so this unifies behavior.) */
  overflow-anchor: none;
}
.lv-header {
  position: sticky;
  top: 0;
  display: grid;
  /* Tracks and minimum width are bound inline from the shared column model. */
  gap: 8px;
  /* Neutral light surface matching the bills header (.grid-head/.head-cell):
     muted uppercase label text on the same surface tone. */
  background: var(--color-surface);
  color: var(--color-text-muted);
  font-size: 12px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  padding: 7px 12px;
  z-index: 2;
  border-bottom: 1px solid var(--color-border);
}
.lv-spacer {
  position: relative;
  /* See `.lv-container.overflow-anchor` — keep the spacer out of native scroll
     anchoring too so prepends never compound with a browser auto-adjust. */
  overflow-anchor: none;
}
/* Zebra striping by ABSOLUTE index across every rendered row (virtualized:
   :nth-child is invalid, so parity comes from the descriptor index). With a
   proposed entry contributing its single super row as one descriptor, `idx`
   still counts one index per entry, so parity stays correct under
   virtualization. Even absolute indices carry the alternate tint; kept before
   any selected rule. */
.lv-row--alt {
  background: var(--color-row-alt);
}
.lv-row {
  position: absolute;
  left: 0;
  right: 0;
  display: grid;
  /* Tracks bound inline from the shared column model. */
  gap: 8px;
  align-items: center;
  padding: 0 12px;
  box-sizing: border-box;
  border-bottom: 1px solid var(--color-border);
  cursor: pointer;
  font-size: 12.5px;
  line-height: 1.35;
}
.lv-row.selected {
  background: var(--color-row-selected);
  color: var(--color-on-selected);
}
/* Selected row flips all plain text to the reversed light foreground. Muted
   cells explicitly opt back in so muted tones read legibly on the blue; the
   edited/matched pills keep their own tinted backgrounds so they stay intact. */
.lv-row.selected .memo,
.lv-row.selected .source:not(.edited) {
  color: var(--color-on-selected);
}
/* Proposed matches share a two-column comparison with actions on the right.
   The row uses the base rows' tracks: its checkbox sits in the select column
   and the comparison spans the rest, so both follow the same widths. The left
   padding gives back the 3px accent border so the tracks match exactly. */
.lv-super {
  position: absolute;
  left: 0;
  right: 0;
  display: grid;
  align-items: center;
  column-gap: 8px;
  padding: 0 12px 0 9px;
  box-sizing: border-box;
  border-bottom: 1px solid var(--color-border);
  border-left: 3px solid var(--color-primary);
  font-size: 12px;
}
.lv-super .super-body {
  grid-column: 2 / -2;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
}
.lv-super .super-cols {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
  flex: 1;
  min-width: 0;
}
.lv-super .super-bank,
.lv-super .super-sched {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}
.lv-super .super-label {
  font-size: 10px;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--color-text-muted);
}
.lv-super .super-bank .super-label {
  color: var(--color-primary);
}
.lv-super .super-payee {
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.lv-super .super-amount {
  color: var(--color-text-muted);
  font-variant-numeric: tabular-nums;
}
.lv-super .super-actions {
  flex: 0 0 auto;
  padding-right: 10px;
  display: flex;
  align-items: center;
  gap: 6px;
}
.payee {
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
/* Label column — the pill clips rather than wraps (the virtualized base rows
   have a fixed 36px height and cannot grow). */
.label-cell {
  display: inline-flex;
  align-items: center;
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  white-space: nowrap;
}
.label-edit {
  display: inline-flex;
  align-items: center;
  min-width: 0;
  max-width: 100%;
  padding: 0;
  border: none;
  background: transparent;
  color: var(--color-text-muted);
  font: inherit;
  cursor: pointer;
}
.memo {
  display: block;
  color: var(--color-text-muted);
  font-size: 11.5px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.num {
  font-family: var(--font-mono);
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.source {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--color-text-muted);
  width: fit-content;
  margin-left: 14px;
}
.source.edited {
  color: var(--color-accent-strong);
  background: var(--color-accent-tint);
  border-radius: var(--radius-sm);
  padding: 2px 6px;
}
.source .matched {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-size: 11px;
  font-weight: 600;
  color: var(--color-primary);
  background: var(--color-primary-tint);
  border-radius: 999px;
  padding: 2px 8px;
  white-space: nowrap;
}
/* Opaque loading overlay: covers the whole table, text centered with strong
   contrast against the opaque surface so it stays legible over table rows. */
.lv-loading {
  position: absolute;
  inset: 0;
  z-index: 5;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--color-surface);
  color: var(--color-text);
  font-weight: 600;
}
.lv-footer {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  padding: 8px 14px;
  background: var(--color-surface);
  border-top: 1px solid var(--color-border);
}
.lv-footer-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-right: auto;
  color: var(--color-text-muted);
  font-size: 12px;
}
.lv-total-value {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  font-size: 17px;
  font-weight: 700;
  color: var(--color-text);
}
</style>
