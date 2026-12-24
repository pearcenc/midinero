import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { getForecast } from '@/api/forecast'
import type { ForecastResponse } from '@/api/types'
import { useForecastStore } from '@/stores/forecast'

vi.mock('@/api/forecast', () => ({
  getForecast: vi.fn(),
}))

const response: ForecastResponse = {
  span: { start: '2026-03-01', end: '2026-03-03' },
  transactions: [
    {
      item_id: 1,
      kind: 'bill',
      due_date: '2026-03-02',
      projection_date: '2026-03-02',
      amount: '-100.00',
      payee: 'ACME',
      account_id: 1,
      account_name: 'Checking',
    },
  ],
  accounts: [
    {
      account_id: 1,
      account_name: 'Checking',
      kind: 'checking',
      current_balance: '500.00',
      daily: [
        { date: '2026-03-01', balance: '500.00' },
        { date: '2026-03-02', balance: '450.00' },
        { date: '2026-03-03', balance: '450.00' },
      ],
    },
    {
      account_id: 2,
      account_name: 'Savings',
      kind: 'savings',
      current_balance: '1000.00',
      daily: [
        { date: '2026-03-01', balance: '1000.00' },
        { date: '2026-03-02', balance: '1000.00' },
        { date: '2026-03-03', balance: '1000.00' },
      ],
    },
  ],
}

describe('forecast store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetAllMocks()
  })

  it('load() stores the projection and marks it loaded', async () => {
    vi.mocked(getForecast).mockResolvedValue(response)
    const store = useForecastStore()
    store.loading = true
    await store.load('2026-03-01', '2026-03-03')
    expect(getForecast).toHaveBeenCalledWith('2026-03-01', '2026-03-03', false)
    expect(store.span).toEqual(response.span)
    expect(store.transactions).toHaveLength(1)
    expect(store.accounts).toHaveLength(2)
    expect(store.loaded).toBe(true)
    expect(store.loading).toBe(false)
  })

  it('splits bank and credit series via bankAccounts/creditCards', () => {
    const store = useForecastStore()
    store.accounts = [
      {
        account_id: 1,
        account_name: 'Checking',
        kind: 'checking',
        current_balance: '10.00',
        daily: [],
      },
      {
        account_id: 2,
        account_name: 'Savings',
        kind: 'savings',
        current_balance: '20.00',
        daily: [],
      },
      {
        account_id: 3,
        account_name: 'Amex',
        kind: 'credit',
        current_balance: '-5.00',
        daily: [],
      },
    ] as never
    expect(store.bankAccounts.map((a) => a.account_id)).toEqual([1, 2])
    expect(store.creditCards.map((a) => a.account_id)).toEqual([3])
  })

  it('aggregateDaily sums the selected accounts per day', () => {
    const store = useForecastStore()
    store.accounts = response.accounts as never
    expect(store.loaded).toBe(false)

    const all = store.aggregateDaily([1, 2])
    expect(all).toEqual([
      { date: '2026-03-01', balance: 1500 },
      { date: '2026-03-02', balance: 1450 },
      { date: '2026-03-03', balance: 1450 },
    ])

    // A single selected account returns its own series (no refetch needed).
    const checkingOnly = store.aggregateDaily([1])
    expect(checkingOnly).toEqual([
      { date: '2026-03-01', balance: 500 },
      { date: '2026-03-02', balance: 450 },
      { date: '2026-03-03', balance: 450 },
    ])
  })

  it('aggregateDaily with no selected accounts returns an empty series', () => {
    const store = useForecastStore()
    store.accounts = response.accounts as never
    expect(store.aggregateDaily([])).toEqual([])
  })
})

describe('forecast store — hide (story #0033)', () => {
  // Consistent synthetic data: checking 1000, a -100 bill on 03-02 and a +50
  // deposit on 03-03, so the cumulative daily balances follow the projection.
  const hiddenResponse: ForecastResponse = {
    span: { start: '2026-03-01', end: '2026-03-03' },
    transactions: [
      {
        item_id: 1,
        kind: 'bill',
        due_date: '2026-03-02',
        projection_date: '2026-03-02',
        amount: '-100.00',
        payee: 'ACME',
        account_id: 1,
        account_name: 'Checking',
      },
      {
        item_id: 2,
        kind: 'deposit',
        due_date: '2026-03-03',
        projection_date: '2026-03-03',
        amount: '50.00',
        payee: 'PAY',
        account_id: 1,
        account_name: 'Checking',
      },
    ],
    accounts: [
      {
        account_id: 1,
        account_name: 'Checking',
        kind: 'checking',
        current_balance: '1000.00',
        daily: [
          { date: '2026-03-01', balance: '1000.00' },
          { date: '2026-03-02', balance: '900.00' },
          { date: '2026-03-03', balance: '950.00' },
        ],
      },
    ],
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetAllMocks()
  })

  it('tracks hidden series and occurrences separately and can restore them', () => {
    const store = useForecastStore()
    store.transactions = hiddenResponse.transactions
    const [t1, t2] = hiddenResponse.transactions

    expect(store.isHidden(t1)).toBe(false)
    store.hideOccurrence(t1.item_id, t1.due_date)
    expect(store.isHidden(t1)).toBe(true)
    expect(store.isHidden(t2)).toBe(false)

    store.hideSeries(t2.item_id)
    expect(store.isHidden(t2)).toBe(true)

    store.showOccurrence(t1.item_id, t1.due_date)
    expect(store.isHidden(t1)).toBe(false)
    expect(store.isHidden(t2)).toBe(true)
  })

  it('effectiveAccounts removes a hidden occurrence from every day from its due date', () => {
    const store = useForecastStore()
    store.accounts = hiddenResponse.accounts
    store.transactions = hiddenResponse.transactions
    store.hideOccurrence(1, '2026-03-02')

    const [acc] = store.effectiveAccounts
    expect(acc.daily.map((d) => d.balance)).toEqual(['1000.00', '1000.00', '1050.00'])
  })

  it('effectiveAccounts removes a hidden series across its occurrences', () => {
    const store = useForecastStore()
    store.accounts = hiddenResponse.accounts
    store.transactions = hiddenResponse.transactions
    store.hideSeries(2)

    const [acc] = store.effectiveAccounts
    expect(acc.daily.map((d) => d.balance)).toEqual(['1000.00', '900.00', '900.00'])
  })

  it('effectiveAccounts with no hidden items returns the raw series', () => {
    const store = useForecastStore()
    store.accounts = hiddenResponse.accounts
    store.transactions = hiddenResponse.transactions
    expect(store.effectiveAccounts).toEqual(hiddenResponse.accounts)
  })

  it('showAll clears both a whole series and its hidden occurrences', () => {
    const store = useForecastStore()
    store.transactions = hiddenResponse.transactions
    store.hideSeries(1)
    store.hideOccurrence(1, '2026-03-02')
    expect(store.hiddenSeries.has(1)).toBe(true)
    expect(store.hiddenOccurrences.size).toBe(1)
    store.showAll(1)
    expect(store.hiddenSeries.has(1)).toBe(false)
    expect(store.hiddenOccurrences.size).toBe(0)
  })
})

it('hides each overdue occurrence from today while leaving past balances flat', () => {
  setActivePinia(createPinia())
  const store = useForecastStore()
  store.transactions = ['2026-01-01', '2026-02-01'].map((due_date) => ({
    ...response.transactions[0],
    due_date,
    projection_date: '2026-03-02',
  }))
  store.accounts = [
    {
      ...response.accounts[0],
      daily: [
        { date: '2026-03-01', balance: '500' },
        { date: '2026-03-02', balance: '300' },
        { date: '2026-03-03', balance: '300' },
      ],
    },
  ]
  store.hideOccurrence(1, '2026-01-01')
  expect(store.effectiveAccounts[0].daily.map((d) => Number(d.balance))).toEqual([
    500, 400, 400,
  ])
  store.hideSeries(1)
  expect(store.effectiveAccounts[0].daily.map((d) => Number(d.balance))).toEqual([
    500, 500, 500,
  ])
})

it('matches the last visible grid row each day to aggregateDaily for selection and hiding', async () => {
  const { forecastRows } = await import('@/utils/forecastRows')
  setActivePinia(createPinia())
  const store = useForecastStore()
  store.accounts = [
    {
      account_id: 1,
      account_name: 'Bank',
      kind: 'checking',
      current_balance: '0.30',
      daily: [
        { date: '2026-03-01', balance: '0.10' },
        { date: '2026-03-02', balance: '0.20' },
      ],
    },
    {
      account_id: 2,
      account_name: 'Card',
      kind: 'credit',
      current_balance: '0',
      daily: [
        { date: '2026-03-01', balance: '0' },
        { date: '2026-03-02', balance: '-1.01' },
      ],
    },
  ]
  store.transactions = [
    {
      ...response.transactions[0],
      due_date: '2026-01-01',
      projection_date: '2026-03-01',
      amount: '-0.10',
    },
    {
      ...response.transactions[0],
      due_date: '2026-02-01',
      projection_date: '2026-03-01',
      amount: '-0.10',
    },
    {
      ...response.transactions[0],
      item_id: 2,
      due_date: '2026-03-02',
      projection_date: '2026-03-02',
      amount: '0.10',
    },
    {
      ...response.transactions[0],
      item_id: -900000021,
      kind: 'credit_payment',
      account_id: 2,
      due_date: '2026-03-02',
      projection_date: '2026-03-02',
      amount: '-1.01',
    },
  ]
  for (const selected of [[1], [1, 2], [2]]) {
    for (const hidden of [false, true]) {
      if (hidden) store.hideOccurrence(1, '2026-01-01')
      else store.showOccurrence(1, '2026-01-01')
      const rows = forecastRows(
        store.transactions,
        store.accounts,
        selected,
        [...store.hiddenSeries],
        [...store.hiddenOccurrences],
      )
      for (const point of store.aggregateDaily(selected)) {
        const last = rows
          .filter(
            (r) =>
              r.transaction.projection_date === point.date && r.balanceCents !== null,
          )
          .at(-1)
        if (last) expect(Number(last.balanceCents) / 100).toBe(point.balance)
      }
    }
  }
})

it('hides both transfer legs together and restores each account balance', () => {
  setActivePinia(createPinia())
  const store = useForecastStore()
  const base = {
    ...response.transactions[0],
    due_date: '2026-02-01',
    projection_date: '2026-03-01',
  }
  store.transactions = [
    { ...base, account_id: 1, amount: '-234.00' },
    { ...base, account_id: 2, kind: 'deposit', amount: '234.00' },
  ]
  store.accounts = [
    {
      ...response.accounts[0],
      account_id: 1,
      current_balance: '1000',
      daily: [{ date: '2026-03-01', balance: '766' }],
    },
    {
      ...response.accounts[1],
      account_id: 2,
      current_balance: '500',
      daily: [{ date: '2026-03-01', balance: '734' }],
    },
  ]
  store.hideOccurrence(1, '2026-02-01')
  expect(store.effectiveAccounts.map((a) => a.daily[0].balance)).toEqual([
    '1000.00',
    '500.00',
  ])
  store.showOccurrence(1, '2026-02-01')
  expect(store.effectiveAccounts.map((a) => a.daily[0].balance)).toEqual(['766', '734'])
  store.hideSeries(1)
  expect(store.effectiveAccounts.map((a) => a.daily[0].balance)).toEqual([
    '1000.00',
    '500.00',
  ])
})
