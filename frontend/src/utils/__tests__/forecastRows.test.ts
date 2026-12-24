import { describe, expect, it } from 'vitest'
import type { ForecastAccountSeries, ForecastTransaction } from '@/api/types'
import { forecastRows } from '@/utils/forecastRows'
import { decimalFromCents, signedCentsOf } from '@/utils/money'

const accounts: ForecastAccountSeries[] = [
  {
    account_id: 1,
    account_name: 'Bank',
    kind: 'checking',
    current_balance: '0.30',
    daily: [],
  },
  {
    account_id: 2,
    account_name: 'Card',
    kind: 'credit',
    current_balance: '0',
    daily: [],
  },
]
const tx = (
  id: number,
  due: string,
  amount: string,
  account = 1,
): ForecastTransaction => ({
  item_id: id,
  kind: account === 2 ? 'credit_payment' : 'bill',
  due_date: due,
  projection_date: due < '2026-03-01' ? '2026-03-01' : due,
  amount,
  account_id: account,
  account_name: 'Account',
  payee: 'Synthetic',
})
const transactions = [
  tx(2, '2026-03-01', '-0.10'),
  tx(1, '2026-02-01', '-0.10'),
  tx(1, '2026-01-01', '-0.10'),
  tx(-900000021, '2026-03-02', '-1.01', 2),
]

describe('forecast running balances', () => {
  it('orders overdue rows oldest first, then today by item, and includes selected cards', () => {
    const rows = forecastRows(transactions, accounts, [1, 2])
    expect(rows.map((r) => r.transaction.due_date)).toEqual([
      '2026-01-01',
      '2026-02-01',
      '2026-03-01',
      '2026-03-02',
    ])
    expect(rows.map((r) => r.balanceCents)).toEqual([20n, 10n, 0n, -101n])
    expect(transactions[0].item_id).toBe(2)
  })
  it('ignores hidden occurrences and series and recomputes for selection', () => {
    expect(
      forecastRows(transactions, accounts, [1], [], ['1:2026-01-01']).map(
        (r) => r.balanceCents,
      ),
    ).toEqual([null, 20n, 10n])
    expect(
      forecastRows(transactions, accounts, [1, 2], [1]).map((r) => r.balanceCents),
    ).toEqual([null, null, 20n, -81n])
    expect(
      forecastRows(transactions, accounts, [2]).map((r) => r.balanceCents),
    ).toEqual([-101n])
    expect(forecastRows(transactions, accounts, [])).toEqual([])
  })
  it('sums exact cents even when the total exceeds the safe float range', () => {
    const large = accounts.map((a) => ({ ...a, current_balance: '90071992547409.90' }))
    const rows = forecastRows([tx(1, '2026-03-01', '-0.01')], large, [1, 2])
    expect(decimalFromCents(rows[0].balanceCents!)).toBe('180143985094819.79')
    expect(signedCentsOf('-0.01')).toBe(-1n)
    expect(() => signedCentsOf('invalid')).toThrow('Invalid money amount')
    expect(decimalFromCents(-1n)).toBe('-0.01')
  })
  it('includes a card payoff from before the first visible day in the running balance', () => {
    const [bank, card] = accounts
    const rows = forecastRows(
      [tx(1, '2026-03-01', '-0.10')],
      [
        { ...bank, daily: [{ date: '2026-03-01', balance: '0.20' }] },
        { ...card, daily: [{ date: '2026-03-01', balance: '-1.01' }] },
      ],
      [1, 2],
    )
    expect(rows.map((r) => r.balanceCents)).toEqual([-81n])
  })
})

it('orders same-day rows by item id independently of API array order', () => {
  const rows = forecastRows(
    [tx(3, '2026-03-01', '0.20'), tx(2, '2026-03-01', '-0.40')],
    accounts,
    [1],
  )
  expect(rows.map((r) => r.transaction.item_id)).toEqual([2, 3])
  expect(rows.map((r) => r.balanceCents)).toEqual([-10n, 10n])
})
