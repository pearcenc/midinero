import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import { getForecast } from '@/api/forecast'
import type {
  ForecastAccountSeries,
  ForecastSpan,
  ForecastTransaction,
} from '@/api/types'
import { decimalFromCents, signedCentsOf } from '@/utils/money'

export interface ForecastDailyPoint {
  date: string
  balance: number
}

/**
 * Single source of truth for the Cash Flow Forecast (feature #0027).
 *
 * Holds the one projection from ``GET /api/forecast`` (story #0028). The server
 * remains authoritative: ``load()`` refetches for a span and replaces every
 * value. ``aggregateDaily`` and ``effectiveAccounts`` are client-side
 * derivations — the per-day sum of the selected accounts and the projection
 * with hidden items removed — so the account toggles (#0032) and row hiding
 * (#0033) never need a refetch.
 */
export const useForecastStore = defineStore('forecast', () => {
  const span = ref<ForecastSpan | null>(null)
  const transactions = ref<ForecastTransaction[]>([])
  const accounts = ref<ForecastAccountSeries[]>([])
  const loading = ref(false)
  const loaded = ref(false)
  const appliedPayoffsToday = ref(false)

  // Bank (checking/savings) versus credit-card account series, split for the
  // two toggle groups in the view. Credit cards are off by default (drawn into
  // the chart only when chosen); a configured card renders a real two-payoff
  // cash-flow line, an unconfigured one a flat current-day balance.
  const bankAccounts = computed(() => accounts.value.filter((a) => a.kind !== 'credit'))
  const creditCards = computed(() => accounts.value.filter((a) => a.kind === 'credit'))

  // View-local, display-time hide state (story #0033). This never mutates the
  // schedule — it is deliberately distinct from Skip (#0030). A whole series is
  // hidden by item id; a single occurrence is hidden by a
  // `${item_id}:${due_date}` key, so the same series can have individual rows
  // hidden without hiding its siblings.
  const hiddenSeries = ref<Set<number>>(new Set())
  const hiddenOccurrences = ref<Set<string>>(new Set())

  const occurrenceKey = (itemId: number, dueDate: string) => `${itemId}:${dueDate}`

  function isHidden(t: ForecastTransaction): boolean {
    return (
      hiddenSeries.value.has(t.item_id) ||
      hiddenOccurrences.value.has(occurrenceKey(t.item_id, t.due_date))
    )
  }

  function hideSeries(itemId: number): void {
    hiddenSeries.value.add(itemId)
  }
  function hideOccurrence(itemId: number, dueDate: string): void {
    hiddenOccurrences.value.add(occurrenceKey(itemId, dueDate))
  }
  function showSeries(itemId: number): void {
    hiddenSeries.value.delete(itemId)
  }
  function showOccurrence(itemId: number, dueDate: string): void {
    hiddenOccurrences.value.delete(occurrenceKey(itemId, dueDate))
  }
  /** Un-hide an item entirely (its series and every hidden occurrence of it). */
  function showAll(itemId: number): void {
    hiddenSeries.value.delete(itemId)
    for (const key of [...hiddenOccurrences.value]) {
      if (key.startsWith(`${itemId}:`)) hiddenOccurrences.value.delete(key)
    }
  }

  let loadSequence = 0
  async function load(
    start: string,
    end: string,
    passive = false,
    payoffsToday = false,
  ): Promise<void> {
    const request = ++loadSequence
    if (!passive) loading.value = true
    try {
      const res = await getForecast(start, end, payoffsToday)
      if (request !== loadSequence) return
      span.value = res.span
      transactions.value = res.transactions
      accounts.value = res.accounts
      appliedPayoffsToday.value = payoffsToday
      loaded.value = true
    } catch (error) {
      if (request === loadSequence) throw error
    } finally {
      if (request === loadSequence) loading.value = false
    }
  }

  /**
   * Per-day aggregate balance = the sum of the included accounts' daily balances.
   * Every account series covers the same calendar days, so the i-th daily point
   * lines up across accounts; an empty selection yields an empty series.
   */
  function aggregateDaily(accountIds: number[]): ForecastDailyPoint[] {
    const selected = effectiveAccounts.value.filter((a) =>
      accountIds.includes(a.account_id),
    )
    if (selected.length === 0) return []
    const first = selected[0]
    return first.daily.map((point, i) => {
      const balance = selected.reduce(
        (sum, a) => sum + signedCentsOf(a.daily[i].balance),
        0n,
      )
      return { date: point.date, balance: Number(decimalFromCents(balance)) }
    })
  }

  /**
   * The per-account daily series with every hidden contribution removed
   * (story #0033). The projection's daily balance is cumulative (``current
   * balance + running sum of occurrences projected on/before day d``), so subtracting
   * a hidden occurrence's signed amount from every day from its projection date onward
   * yields exactly the series as if it had never been projected. The chart
   * (#0029) renders from this, so both the per-account lines and the aggregate
   * area fill drop hidden items together.
   */
  const effectiveAccounts = computed<ForecastAccountSeries[]>(() => {
    // For each account, the amount to remove on each day from a hidden item's
    // projection date onward, accumulated across all hidden items of that account.
    const deltas = new Map<number, Map<string, bigint>>()
    for (const t of transactions.value) {
      if (!isHidden(t)) continue
      let byDate = deltas.get(t.account_id)
      if (!byDate) {
        byDate = new Map()
        deltas.set(t.account_id, byDate)
      }
      byDate.set(
        t.projection_date,
        (byDate.get(t.projection_date) ?? 0n) + signedCentsOf(t.amount),
      )
    }
    return accounts.value.map((acc) => {
      const byDate = deltas.get(acc.account_id)
      if (!byDate) return acc
      let removed = 0n
      return {
        ...acc,
        daily: acc.daily.map((d) => {
          removed += byDate.get(d.date) ?? 0n
          return {
            date: d.date,
            balance: decimalFromCents(signedCentsOf(d.balance) - removed),
          }
        }),
      }
    })
  })

  return {
    span,
    transactions,
    accounts,
    bankAccounts,
    creditCards,
    loading,
    loaded,
    appliedPayoffsToday,
    hiddenSeries,
    hiddenOccurrences,
    isHidden,
    hideSeries,
    hideOccurrence,
    showSeries,
    showOccurrence,
    showAll,
    load,
    aggregateDaily,
    effectiveAccounts,
  }
})
