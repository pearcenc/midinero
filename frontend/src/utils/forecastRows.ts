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
  const selectedAccounts = accounts.filter((a) => selected.has(a.account_id))
  const selectedTransactions = transactions.filter((t) => selected.has(t.account_id))
  const firstDay = selectedAccounts.find((a) => a.daily.length)?.daily[0].date
  const firstDayAmounts = new Map<number, bigint>()
  for (const t of selectedTransactions) {
    if (t.projection_date !== firstDay) continue
    firstDayAmounts.set(
      t.account_id,
      (firstDayAmounts.get(t.account_id) ?? 0n) + signedCentsOf(t.amount),
    )
  }
  // Back out first-day rows to retain any payoffs before the visible span.
  let balance = selectedAccounts.reduce((sum, account) => {
    const firstPoint = account.daily[0]
    if (!firstPoint) return sum + signedCentsOf(account.current_balance)
    return (
      sum +
      signedCentsOf(firstPoint.balance) -
      (firstDayAmounts.get(account.account_id) ?? 0n)
    )
  }, 0n)
  return selectedTransactions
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
