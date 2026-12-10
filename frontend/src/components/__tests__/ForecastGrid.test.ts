import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, describe, expect, it } from 'vitest'
import { nextTick } from 'vue'

import ForecastGrid, { rowIndexForDate } from '@/components/forecast/ForecastGrid.vue'
import { usePrivacyStore } from '@/stores/privacy'
import type { ForecastTransaction } from '@/api/types'

const transactions: ForecastTransaction[] = [
  {
    item_id: 1,
    kind: 'bill',
    due_date: '2024-06-15',
    projection_date: '2024-06-15',
    amount: '-125.00',
    payee: 'Acme Electric',
    account_id: 10,
    account_name: 'Checking',
  },
  {
    item_id: 2,
    kind: 'deposit',
    due_date: '2024-06-01',
    projection_date: '2024-06-01',
    amount: '2500.00',
    payee: 'Acme Corp',
    account_id: 10,
    account_name: 'Checking',
  },
  {
    item_id: 3,
    kind: 'bill',
    due_date: '2024-06-20',
    projection_date: '2024-06-20',
    amount: '-40.00',
    payee: 'Netflix',
    account_id: 20,
    account_name: 'Savings',
  },
]

describe('ForecastGrid', () => {
  it('renders bill and deposit rows with signed currency amounts', () => {
    const wrapper = mount(ForecastGrid, {
      props: {
        transactions,
        selectedAccountIds: [10, 20],
        hiddenSeries: [],
        hiddenOccurrences: [],
      },
    })

    expect(wrapper.text()).toContain('Acme Electric')
    expect(wrapper.text()).toContain('Acme Corp')
    expect(wrapper.text()).toContain('Netflix')
    expect(wrapper.text()).toContain('-$125.00')
    expect(wrapper.text()).toContain('$2,500.00')
  })

  it('filters rows to the selected accounts', () => {
    const wrapper = mount(ForecastGrid, {
      props: {
        transactions,
        selectedAccountIds: [10],
        hiddenSeries: [],
        hiddenOccurrences: [],
      },
    })

    expect(wrapper.text()).toContain('Acme Electric')
    expect(wrapper.text()).toContain('Acme Corp')
    expect(wrapper.text()).not.toContain('Netflix')
    // Only account 10 remains: items 1 and 2.
    expect(wrapper.findAll('[data-test^="skip-"]')).toHaveLength(2)
  })

  it('emits skip with the item id when a row Skip button is clicked', async () => {
    const wrapper = mount(ForecastGrid, {
      props: {
        transactions,
        selectedAccountIds: [10, 20],
        hiddenSeries: [],
        hiddenOccurrences: [],
      },
    })

    await wrapper.find('[data-test="skip-1"]').trigger('click')

    expect(wrapper.emitted('skip')![0]).toEqual([1])
  })

  it('shows an empty state when no rows match', () => {
    const wrapper = mount(ForecastGrid, {
      props: {
        transactions,
        selectedAccountIds: [99],
        hiddenSeries: [],
        hiddenOccurrences: [],
      },
    })

    expect(wrapper.find('[data-test="forecast-grid"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('No projected transactions')
  })

  it('stripes alternate rows with the shared alt tint by render index', () => {
    const wrapper = mount(ForecastGrid, {
      props: {
        transactions,
        selectedAccountIds: [10, 20],
        hiddenSeries: [],
        hiddenOccurrences: [],
      },
    })

    // Rows are sorted by due date: Acme (2024-06-01, idx 0), Duke (06-15, idx
    // 1), Netflix (06-20, idx 2). Alternate render indices carry the tint —
    // the same parity as the ledger/bills grids.
    const rows = wrapper.findAll('[data-test^="forecast-row-"]')
    expect(rows).toHaveLength(3)
    expect(rows[0].classes()).toContain('grid-row--alt')
    expect(rows[1].classes()).not.toContain('grid-row--alt')
    expect(rows[2].classes()).toContain('grid-row--alt')
  })

  it('renders a credit-card payoff as a display-only row with no actions', () => {
    const cardPayments: ForecastTransaction[] = [
      {
        item_id: -900000907,
        kind: 'credit_payment',
        due_date: '2024-06-18',
        projection_date: '2024-06-18',
        amount: '457.20',
        payee: 'Card payment',
        account_id: 30,
        account_name: 'Amex',
      },
      {
        item_id: -900000908,
        kind: 'credit_payment',
        due_date: '2024-07-18',
        projection_date: '2024-07-18',
        amount: '0.00',
        payee: 'Card payment',
        account_id: 30,
        account_name: 'Amex',
      },
    ]
    const wrapper = mount(ForecastGrid, {
      props: {
        transactions: cardPayments,
        selectedAccountIds: [30],
        hiddenSeries: [],
        hiddenOccurrences: [],
      },
    })

    // Both payoff rows render, badged, with no Skip or Hide affordance.
    const rows = wrapper.findAll('[data-test^="forecast-row-"]')
    expect(rows).toHaveLength(2)
    expect(wrapper.text()).toContain('Card payment')
    expect(wrapper.findAll('[data-test="payoff-badge"]').length).toBe(2)
    expect(wrapper.find('[data-test^="skip-"]').exists()).toBe(false)
    expect(wrapper.find('[data-test^="hide-"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="hide-menu"]').exists()).toBe(false)
  })

  it('still shows the empty state when no rows exist', () => {
    const wrapper = mount(ForecastGrid, {
      props: {
        transactions: [],
        selectedAccountIds: [],
        hiddenSeries: [],
        hiddenOccurrences: [],
      },
    })
    expect(wrapper.text()).toContain('No projected transactions')
  })
})

describe('ForecastGrid hide (story #0033)', () => {
  const baseProps = {
    transactions,
    selectedAccountIds: [10, 20],
    hiddenSeries: [] as number[],
    hiddenOccurrences: [] as string[],
  }

  it('opens the hide menu from the row Hide button with both scopes', async () => {
    const wrapper = mount(ForecastGrid, { props: baseProps })

    expect(wrapper.find('[data-test="hide-menu"]').exists()).toBe(false)
    await wrapper.get('[data-test="hide-1"]').trigger('click')
    expect(wrapper.find('[data-test="hide-menu"]').exists()).toBe(true)
    expect(wrapper.get('[data-test="hide-occ-1"]').text()).toBe('Hide occurrence')
    expect(wrapper.get('[data-test="hide-series-1"]').text()).toBe('Hide series')
  })

  it('right-clicking a row opens the same hide menu', async () => {
    const wrapper = mount(ForecastGrid, { props: baseProps })

    await wrapper.get('[data-test="forecast-row-1"]').trigger('contextmenu')
    expect(wrapper.find('[data-test="hide-menu"]').exists()).toBe(true)
  })

  it('choosing "hide occurrence" emits a hide event scoped to that row', async () => {
    const wrapper = mount(ForecastGrid, { props: baseProps })

    await wrapper.get('[data-test="hide-1"]').trigger('click')
    await wrapper.get('[data-test="hide-occ-1"]').trigger('click')

    expect(wrapper.emitted('hide')![0]).toEqual([
      { itemId: 1, dueDate: '2024-06-15', scope: 'occurrence' },
    ])
  })

  it('choosing "hide series" emits a hide event scoped to the whole series', async () => {
    const wrapper = mount(ForecastGrid, { props: baseProps })

    await wrapper.get('[data-test="hide-1"]').trigger('click')
    await wrapper.get('[data-test="hide-series-1"]').trigger('click')

    expect(wrapper.emitted('hide')![0]).toEqual([
      { itemId: 1, dueDate: '2024-06-15', scope: 'series' },
    ])
  })

  it('grays out a hidden row and marks it with a hidden badge', async () => {
    const wrapper = mount(ForecastGrid, {
      props: { ...baseProps, hiddenSeries: [1] },
    })

    const row = wrapper.get('[data-test="forecast-row-1"]')
    expect(row.classes()).toContain('hidden')
    expect(wrapper.find('[data-test="hidden-badge"]').text()).toBe('hidden')
  })

  it('shows a Show button for a hidden row that emits unhide', async () => {
    const wrapper = mount(ForecastGrid, {
      props: { ...baseProps, hiddenOccurrences: ['1:2024-06-15'] },
    })

    await wrapper.get('[data-test="show-1"]').trigger('click')
    expect(wrapper.emitted('unhide')![0]).toEqual([
      { itemId: 1, dueDate: '2024-06-15', scope: 'series' },
    ])
  })

  it('renders a future-dated register row with no Skip action (issue #0036)', () => {
    // A register entry (projected at its date) has a negative item id and is
    // not a schedule occurrence, so it must not offer a Skip button.
    const withRegister = [
      ...transactions,
      {
        item_id: -501,
        kind: 'bill' as const,
        due_date: '2024-06-25',
        projection_date: '2024-06-25',
        amount: '-250.00',
        payee: 'Future Registered Bill',
        account_id: 10,
        account_name: 'Checking',
      },
    ]
    const wrapper = mount(ForecastGrid, {
      props: {
        transactions: withRegister,
        selectedAccountIds: [10, 20],
        hiddenSeries: [],
        hiddenOccurrences: [],
      },
    })

    expect(wrapper.text()).toContain('Future Registered Bill')
    // The register row renders but has no Skip affordance.
    expect(wrapper.find('[data-test="skip--501"]').exists()).toBe(false)
    // A normal series row still does.
    expect(wrapper.find('[data-test="skip-1"]').exists()).toBe(true)
  })
})

describe('ForecastGrid (mask enabled)', () => {
  afterEach(() => {
    // Clear the active pinia so the `formatMoney` guard stays unmasked for
    // sibling tests.
    setActivePinia(undefined)
  })

  it('masks every amount at a single-thousands magnitude', () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    usePrivacyStore().maskEnabled = true

    const wrapper = mount(ForecastGrid, {
      props: {
        transactions,
        selectedAccountIds: [10, 20],
        hiddenSeries: [],
        hiddenOccurrences: [],
      },
      global: { plugins: [pinia] },
    })

    expect(wrapper.text()).toContain('Acme Electric')
    expect(wrapper.text()).toContain('-$X,XXX.XX')
    expect(wrapper.text()).toContain('$X,XXX.XX')
    expect(wrapper.text()).not.toContain('-$125.00')
  })
})

// ---- scroll to a clicked chart date (story #0246) ----------------------------

describe('rowIndexForDate', () => {
  const dates = ['2024-06-01', '2024-06-15', '2024-06-15', '2024-06-20']

  it('finds the row on an exact date, taking the first of a shared day', () => {
    expect(rowIndexForDate(dates, '2024-06-15')).toBe(1)
  })

  it('falls forward to the next row when the day has no transaction', () => {
    expect(rowIndexForDate(dates, '2024-06-10')).toBe(1)
  })

  it('lands on the first row for a date before the whole span', () => {
    expect(rowIndexForDate(dates, '2024-01-01')).toBe(0)
  })

  it('reports no row for a date past the last one', () => {
    expect(rowIndexForDate(dates, '2024-07-01')).toBe(-1)
  })

  it('reports no row for an empty grid', () => {
    expect(rowIndexForDate([], '2024-06-15')).toBe(-1)
  })
})

describe('ForecastGrid scrollToDate', () => {
  function mountGrid() {
    return mount(ForecastGrid, {
      props: {
        transactions,
        selectedAccountIds: [10, 20],
        hiddenSeries: [],
        hiddenOccurrences: [],
      },
      attachTo: document.body,
    })
  }

  it('highlights the row for the clicked date', async () => {
    const wrapper = mountGrid()
    // Rows sort by due date: 06-01 Acme, 06-15 Duke, 06-20 Netflix.
    wrapper.vm.scrollToDate('2024-06-15')
    await nextTick()

    const rows = wrapper.findAll('tbody tr')
    expect(rows[1].classes()).toContain('targeted')
    expect(rows[0].classes()).not.toContain('targeted')
    wrapper.unmount()
  })

  it('highlights the next row when the clicked day has no transaction', async () => {
    const wrapper = mountGrid()
    wrapper.vm.scrollToDate('2024-06-17')
    await nextTick()

    expect(wrapper.findAll('tbody tr')[2].classes()).toContain('targeted')
    wrapper.unmount()
  })

  it('leaves every row unhighlighted for a date past the last row', async () => {
    const wrapper = mountGrid()
    wrapper.vm.scrollToDate('2025-01-01')
    await nextTick()

    expect(
      wrapper.findAll('tbody tr').some((r) => r.classes().includes('targeted')),
    ).toBe(false)
    wrapper.unmount()
  })

  it('scrolls the container so the targeted row clears the sticky header', async () => {
    const wrapper = mountGrid()
    const container = wrapper.find('[data-test="forecast-grid"]').element as HTMLElement
    // jsdom has no layout, so stub the three measurements the scroll math reads:
    // the container top, the row top, and the sticky header height.
    container.getBoundingClientRect = () => ({ top: 100 }) as DOMRect
    const row = wrapper.findAll('tbody tr')[2].element as HTMLElement
    row.getBoundingClientRect = () => ({ top: 460 }) as DOMRect
    Object.defineProperty(container.querySelector('thead')!, 'clientHeight', {
      configurable: true,
      value: 20,
    })

    wrapper.vm.scrollToDate('2024-06-20')
    await nextTick()

    // 0 + (460 - 100) - 20
    expect(container.scrollTop).toBe(340)
    wrapper.unmount()
  })
})

it('stacks overdue occurrences oldest first on today and hides by original date', async () => {
  setActivePinia(createPinia())
  const wrapper = mount(ForecastGrid, {
    props: {
      selectedAccountIds: [10],
      transactions: ['2024-06-15', '2024-05-15', '2024-04-15'].map((due_date) => ({
        ...transactions[0],
        due_date,
        projection_date: '2024-06-15',
      })),
    },
  })
  const rows = wrapper.findAll('tbody tr')
  expect(rows.map((r) => r.find('td').text().replace(/\s+/g, ' '))).toEqual([
    '2024-06-15 Overdue · due 2024-04-15',
    '2024-06-15 Overdue · due 2024-05-15',
    '2024-06-15',
  ])
  await rows[0].get('[data-test="hide-1"]').trigger('click')
  await rows[0].get('[data-test="hide-occ-1"]').trigger('click')
  expect(wrapper.emitted('hide')).toEqual([
    [{ itemId: 1, dueDate: '2024-04-15', scope: 'occurrence' }],
  ])
  ;(wrapper.vm as unknown as { scrollToDate: (date: string) => void }).scrollToDate(
    '2024-06-15',
  )
  await nextTick()
  expect(rows[0].classes()).toContain('targeted')
})

it('renders Amount and Balance last, masks it, and recomputes when accounts or hiding change', async () => {
  setActivePinia(createPinia())
  const privacy = usePrivacyStore()
  privacy.maskEnabled = false
  const wrapper = mount(ForecastGrid, {
    props: {
      transactions: [{ ...transactions[0], amount: '-125.01' }],
      accounts: [
        {
          account_id: 10,
          account_name: 'Checking',
          kind: 'checking',
          current_balance: '100.00',
          daily: [],
        },
        {
          account_id: 20,
          account_name: 'Card',
          kind: 'credit',
          current_balance: '50.00',
          daily: [],
        },
      ],
      selectedAccountIds: [10],
    },
  })
  expect(wrapper.findAll('th').map((h) => h.text())).toEqual([
    'Date',
    'Payee',
    'Account',
    'Actions',
    'Amount',
    'Balance',
  ])
  expect(wrapper.get('[data-test="running-balance"]').text()).toBe('-$25.01')
  expect(wrapper.get('[data-test="running-balance"]').classes()).toContain('negative')
  privacy.maskEnabled = true
  await nextTick()
  expect(wrapper.get('[data-test="running-balance"]').text()).toBe('-$X,XXX.XX')
  privacy.maskEnabled = false
  await wrapper.setProps({ selectedAccountIds: [10, 20] })
  expect(wrapper.get('[data-test="running-balance"]').text()).toBe('$24.99')
  await wrapper.setProps({ hiddenOccurrences: ['1:2024-06-15'] })
  expect(wrapper.get('[data-test="running-balance"]').text()).toBe('')
  await wrapper.setProps({ hiddenOccurrences: [] })
  expect(wrapper.get('[data-test="running-balance"]').text()).toBe('$24.99')
})

it('renders both transfer legs and hides them by their shared occurrence identity', async () => {
  setActivePinia(createPinia())
  const from = { ...transactions[0], amount: '-125.00' }
  const to = {
    ...from,
    account_id: 20,
    account_name: 'Savings',
    kind: 'deposit' as const,
    amount: '125.00',
  }
  const wrapper = mount(ForecastGrid, {
    props: {
      transactions: [from, to],
      selectedAccountIds: [10, 20],
      accounts: [
        {
          account_id: 10,
          account_name: 'Checking',
          kind: 'checking',
          current_balance: '1000',
          daily: [],
        },
        {
          account_id: 20,
          account_name: 'Savings',
          kind: 'savings',
          current_balance: '500',
          daily: [],
        },
      ],
    },
  })
  expect(wrapper.findAll('[data-test="running-balance"]').map((r) => r.text())).toEqual(
    ['$1,375.00', '$1,500.00'],
  )
  await wrapper.findAll('[data-test="hide-1"]')[1].trigger('click')
  await wrapper.get('[data-test="hide-occ-1"]').trigger('click')
  expect(wrapper.emitted('hide')).toEqual([
    [{ itemId: 1, dueDate: from.due_date, scope: 'occurrence' }],
  ])
  await wrapper.setProps({ hiddenOccurrences: [`1:${from.due_date}`] })
  expect(wrapper.findAll('tbody tr.hidden')).toHaveLength(2)
  expect(wrapper.findAll('[data-test="running-balance"]').map((r) => r.text())).toEqual(
    ['', ''],
  )
})

it('selects the projection date by click or keyboard without selecting on row actions', async () => {
  const wrapper = mount(ForecastGrid, {
    props: {
      transactions: [{ ...transactions[0], projection_date: '2026-10-17' }],
      selectedAccountIds: [10],
    },
  })
  const row = wrapper.get('[data-test="forecast-row-1"]')
  await row.get('[data-test="hide-1"]').trigger('click')
  expect(wrapper.emitted('date-click')).toBeUndefined()
  await row.trigger('click')
  expect(wrapper.emitted('date-click')).toEqual([['2026-10-17']])
  expect(row.attributes('aria-selected')).toBe('true')
  await row.trigger('keydown', { key: 'Enter' })
  expect(wrapper.emitted('date-click')).toHaveLength(2)
})
