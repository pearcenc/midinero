import type { ForecastAccountSeries, ForecastTransaction } from '@/api/types'
import { signedCentsOf } from '@/utils/money'

export interface ForecastRow {
  transaction: ForecastTransaction
  balanceCents: bigint | null
}

/** Selected-account balances after each visible occurrence, in grid order (#0386). */
export function forecastRows(
  transactions: readonly ForecastTransaction[],
  accounts: readonly ForecastAccountSeries[],
  selectedAccountIds: readonly number[],
  hiddenSeries: readonly number[] = [],
  hiddenOccurrences: readonly string[] = [],
): ForecastRow[] {
  const selected = new Set(selectedAccountIds)
  const series = new Set(hiddenSeries)
  const occurrences = new Set(hiddenOccurrences)
  let balance = accounts
    .filter((a) => selected.has(a.account_id))
    .reduce((sum, a) => sum + signedCentsOf(a.current_balance), 0n)
  return transactions
    .filter((t) => selected.has(t.account_id))
    .sort(
      (a, b) =>
        a.projection_date.localeCompare(b.projection_date) ||
        a.due_date.localeCompare(b.due_date) ||
        a.item_id - b.item_id,
    )
    .map((transaction) => {
      const hidden =
        series.has(transaction.item_id) ||
        occurrences.has(`${transaction.item_id}:${transaction.due_date}`)
      if (!hidden) balance += signedCentsOf(transaction.amount)
      return { transaction, balanceCents: hidden ? null : balance }
    })
}
