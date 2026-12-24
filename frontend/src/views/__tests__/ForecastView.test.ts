import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import ForecastView from '@/views/ForecastView.vue'
import { getForecast } from '@/api/forecast'
import { getRecurring, skipRecurring } from '@/api/recurring'
import { usePrivacyStore } from '@/stores/privacy'
import type { ForecastResponse, RecurringGridRow } from '@/api/types'

vi.mock('@/api/forecast', () => ({
  getForecast: vi.fn(),
}))

vi.mock('@/api/recurring', () => ({
  getRecurring: vi.fn(),
  skipRecurring: vi.fn(),
  listRecurring: vi.fn(),
}))

// Records the scrollToDate calls the view forwards from the chart (#0246).
// Hoisted so the (hoisted) vi.mock factory below can close over it.
const { scrollToDate } = vi.hoisted(() => ({ scrollToDate: vi.fn() }))

// Presentational-only stubs keep the test off ECharts' canvas machinery while
// still exercising the view's wiring (it must hand the store data to both, and
// route their skip/hide/unhide events back to the store).
vi.mock('@/components/forecast/ForecastChart.vue', () => ({
  default: {
    name: 'ForecastChart',
    props: ['accounts', 'selectedAccountIds', 'maskEnabled', 'selectedDate'],
    emits: ['date-click'],
    template:
      '<div data-test="forecast-chart">' +
      '<button data-test="stub-date-click" @click="$emit(\'date-click\', \'2026-03-20\')">click</button>' +
      '</div>',
  },
}))

vi.mock('@/components/forecast/ForecastGrid.vue', () => ({
  default: {
    name: 'ForecastGrid',
    props: ['transactions', 'selectedAccountIds', 'hiddenSeries', 'hiddenOccurrences'],
    emits: ['skip', 'hide', 'unhide', 'date-click'],
    // An Options-API stub exposes its methods on the template ref, which is how
    // the view reaches the real grid's `scrollToDate`.
    methods: { scrollToDate },
    template:
      '<div data-test="forecast-grid">' +
      '<button data-test="stub-skip" @click="$emit(\'skip\', 1)">skip</button>' +
      "<button data-test=\"stub-hide-series\" @click=\"$emit('hide', { itemId: 1, dueDate: '2026-03-15', scope: 'series' })\">hide</button>" +
      "<button data-test=\"stub-unhide\" @click=\"$emit('unhide', { itemId: 1, dueDate: '2026-03-15', scope: 'series' })\">unhide</button>" +
      '</div>',
  },
}))

function iso(d: Date): string {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

const forecast: ForecastResponse = {
  span: { start: '2026-03-01', end: '2026-03-30' },
  transactions: [
    {
      item_id: 1,
      kind: 'bill',
      due_date: '2026-03-15',
      projection_date: '2026-03-15',
      amount: '-85.25',
      payee: 'Acme',
      account_id: 1,
      account_name: 'Checking',
    },
    {
      item_id: 2,
      kind: 'deposit',
      due_date: '2026-03-20',
      projection_date: '2026-03-20',
      amount: '1200.00',
      payee: 'Acme',
      account_id: 2,
      account_name: 'Savings',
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
        { date: '2026-03-15', balance: '414.75' },
        { date: '2026-03-30', balance: '414.75' },
      ],
    },
    {
      account_id: 2,
      account_name: 'Savings',
      kind: 'savings',
      current_balance: '1000.00',
      daily: [
        { date: '2026-03-01', balance: '1000.00' },
        { date: '2026-03-20', balance: '2200.00' },
        { date: '2026-03-30', balance: '2200.00' },
      ],
    },
  ],
}

const row: RecurringGridRow = {
  budget_only: false,
  id: 1,
  kind: 'bill',
  payee: 'Acme',
  payee_id: 1,
  account_id: 1,
  account_name: 'Checking',
  amount: '85.25',
  frequency: 'monthly',
  frequency_label: 'Monthly',
  next_date: '2026-03-15',
  remaining_count: null,
  memo: null,
  active: true,
  label: null,
  due_date: '2026-03-15',
  occurrence_status: 'pending',
  scheduled_amount: '85.25',
  amount_overridden: false,
  overdue_days: 0,
  last_posted: null,
  liveness: 'active',
}

describe('ForecastView', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetAllMocks()
  })

  it('loads a 90-day span and hands the store data to both panels', async () => {
    vi.mocked(getForecast).mockResolvedValue(forecast)
    const wrapper = mount(ForecastView)
    await flushPromises()

    const today = new Date()
    const end = new Date(today)
    end.setDate(end.getDate() + 89)
    expect(getForecast).toHaveBeenCalledWith(iso(today), iso(end), false)

    expect(wrapper.find('[data-test="forecast-chart"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="forecast-grid"]').exists()).toBe(true)
    expect(wrapper.get('[data-test="forecast-span"]').text()).toContain('2026-03-01')
    // passes the loaded projections into the components
    expect(wrapper.getComponent({ name: 'ForecastChart' }).props('accounts')).toEqual(
      forecast.accounts,
    )
    expect(
      wrapper.getComponent({ name: 'ForecastGrid' }).props('transactions'),
    ).toEqual(forecast.transactions)
  })

  it('opens the skip dialog for a projected occurrence then reloads after skip', async () => {
    vi.mocked(getForecast).mockResolvedValue(forecast)
    vi.mocked(getRecurring).mockResolvedValue(row)
    vi.mocked(skipRecurring).mockResolvedValue(row)

    const wrapper = mount(ForecastView)
    await flushPromises()

    await wrapper.get('[data-test="stub-skip"]').trigger('click')
    await flushPromises()
    expect(getRecurring).toHaveBeenCalledWith(1)
    expect(document.querySelector('[data-test="skip-dialog"]')).not.toBeNull()

    const confirm = document.querySelector(
      '[data-test="skip-confirm"]',
    ) as HTMLButtonElement
    confirm?.click()
    await flushPromises()
    expect(skipRecurring).toHaveBeenCalledWith(1, 'earliest')
    expect(getForecast).toHaveBeenCalledTimes(2)
  })

  it('surfaces a load error instead of the panels', async () => {
    vi.mocked(getForecast).mockRejectedValue(new Error('boom'))
    const wrapper = mount(ForecastView)
    await flushPromises()
    expect(wrapper.get('[data-test="forecast-error"]').text()).toContain('boom')
    expect(wrapper.find('[data-test="forecast-chart"]').exists()).toBe(false)
  })

  describe('date-span presets (story #0031)', () => {
    it('90 days refetches today through today + 89', async () => {
      vi.mocked(getForecast).mockResolvedValue(forecast)
      const wrapper = mount(ForecastView)
      await flushPromises()
      vi.mocked(getForecast).mockClear()

      await wrapper.get('[data-test="span-90"]').trigger('click')
      await flushPromises()

      const today = new Date()
      const end = new Date(today)
      end.setDate(end.getDate() + 89)
      expect(getForecast).toHaveBeenCalledWith(iso(today), iso(end), false)
    })

    it('year to date refetches Jan 1 through today', async () => {
      vi.mocked(getForecast).mockResolvedValue(forecast)
      const wrapper = mount(ForecastView)
      await flushPromises()
      vi.mocked(getForecast).mockClear()

      await wrapper.get('[data-test="span-ytd"]').trigger('click')
      await flushPromises()

      const now = new Date()
      expect(getForecast).toHaveBeenLastCalledWith(
        iso(new Date(now.getFullYear(), 0, 1)),
        iso(now),
        false,
      )
    })

    it('custom span refetches with the entered dates', async () => {
      vi.mocked(getForecast).mockResolvedValue(forecast)
      const wrapper = mount(ForecastView)
      await flushPromises()
      vi.mocked(getForecast).mockClear()

      await wrapper.get('[data-test="span-custom"]').trigger('click')
      await flushPromises()

      const start = wrapper.get('[data-test="custom-start"]')
      const end = wrapper.get('[data-test="custom-end"]')
      await start.setValue('2026-05-01')
      await start.trigger('change')
      await end.setValue('2026-08-01')
      await end.trigger('change')
      await flushPromises()

      expect(getForecast).toHaveBeenLastCalledWith('2026-05-01', '2026-08-01', false)
    })
  })

  describe('account toggles (story #0032)', () => {
    it('defaults every account on and filters it out of both panels when toggled off', async () => {
      vi.mocked(getForecast).mockResolvedValue(forecast)
      const wrapper = mount(ForecastView)
      await flushPromises()

      const chart = wrapper.getComponent({ name: 'ForecastChart' })
      const grid = wrapper.getComponent({ name: 'ForecastGrid' })
      expect(chart.props('selectedAccountIds')).toEqual([1, 2])
      expect(grid.props('selectedAccountIds')).toEqual([1, 2])

      await wrapper.get('[data-test="account-2"]').find('input').setValue(false)
      await flushPromises()

      expect(chart.props('selectedAccountIds')).toEqual([1])
      expect(grid.props('selectedAccountIds')).toEqual([1])
    })
  })

  describe('credit cards', () => {
    it('splits cards into their own group and includes them in the forecast by default', async () => {
      const payoff: {
        item_id: number
        kind: 'credit_payment'
        due_date: string
        projection_date: string
        amount: string
        payee: string
        account_id: number
        account_name: string
      } = {
        item_id: -900000031,
        kind: 'credit_payment',
        due_date: '2026-04-24',
        projection_date: '2026-04-24',
        amount: '457.20',
        payee: 'Card payment',
        account_id: 3,
        account_name: 'Amex',
      }
      const creditForecast: ForecastResponse = {
        ...forecast,
        transactions: [...forecast.transactions, payoff],
        accounts: [
          ...forecast.accounts,
          {
            account_id: 3,
            account_name: 'Amex',
            kind: 'credit',
            current_balance: '-457.20',
            daily: [],
          },
        ],
      }
      vi.mocked(getForecast).mockResolvedValue(creditForecast)
      const wrapper = mount(ForecastView)
      await flushPromises()

      // The card lives in its own group and is checked by default.
      const cardToggle = wrapper.get('[data-test="credit-3"]')
      expect((cardToggle.find('input').element as HTMLInputElement).checked).toBe(true)

      // Banks and cards are all selected by default.
      const chart = wrapper.getComponent({ name: 'ForecastChart' })
      const grid = wrapper.getComponent({ name: 'ForecastGrid' })
      expect(chart.props('selectedAccountIds')).toEqual([1, 2, 3])
      expect(chart.props('accounts')).toHaveLength(3)
      // The grid still receives the card's payoff transactions from the store.
      expect(grid.props('transactions')).toContainEqual(payoff)

      // Toggling the card off removes it from the chart/Aggregate selection and
      // keeps its source payoff rows available to the grid.
      await cardToggle.find('input').setValue(false)
      await flushPromises()
      expect(chart.props('selectedAccountIds')).toEqual([1, 2])
      expect(grid.props('transactions')).toContainEqual(payoff)

      const payoffToggle = wrapper.get('[data-test="credit-payoffs-today"]')
      const checkbox = payoffToggle.get('input')
      expect(checkbox.element.checked).toBe(false)
      expect(payoffToggle.text()).toMatch(/^\(\s*Cash net of credit card debt\)$/)
      await checkbox.setValue(true)
      await flushPromises()
      expect(getForecast).toHaveBeenLastCalledWith(
        expect.any(String),
        expect.any(String),
        true,
      )
      await wrapper.get('[data-test="span-30"]').trigger('click')
      await flushPromises()
      expect(getForecast).toHaveBeenLastCalledWith(
        expect.any(String),
        expect.any(String),
        true,
      )
      await checkbox.setValue(false)
      await flushPromises()
      expect(getForecast).toHaveBeenLastCalledWith(
        expect.any(String),
        expect.any(String),
        false,
      )
    })
  })

  describe('row hiding (story #0033)', () => {
    it('hiding a series updates the grid hidden state and the chart balances', async () => {
      vi.mocked(getForecast).mockResolvedValue(forecast)
      const wrapper = mount(ForecastView)
      await flushPromises()

      await wrapper.get('[data-test="stub-hide-series"]').trigger('click')
      await flushPromises()

      const grid = wrapper.getComponent({ name: 'ForecastGrid' })
      expect(grid.props('hiddenSeries')).toEqual([1])

      // The chart now reads the adjusted series: account 1's balance no longer
      // reflects the -85.25 Acme bill from 03-15 onward.
      const accounts = wrapper
        .getComponent({ name: 'ForecastChart' })
        .props('accounts') as { account_id: number; daily: { balance: string }[] }[]
      const checking = accounts.find((a) => a.account_id === 1)!
      expect(checking.daily.map((d) => d.balance)).toEqual([
        '500.00',
        '500.00',
        '500.00',
      ])
    })

    it('unhiding restores the series to the grid and the chart', async () => {
      vi.mocked(getForecast).mockResolvedValue(forecast)
      const wrapper = mount(ForecastView)
      await flushPromises()

      await wrapper.get('[data-test="stub-hide-series"]').trigger('click')
      await flushPromises()
      await wrapper.get('[data-test="stub-unhide"]').trigger('click')
      await flushPromises()

      const grid = wrapper.getComponent({ name: 'ForecastGrid' })
      expect(grid.props('hiddenSeries')).toEqual([])
      // Account 1 is back to the raw daily balances.
      const accounts = wrapper
        .getComponent({ name: 'ForecastChart' })
        .props('accounts') as { account_id: number; daily: { balance: string }[] }[]
      const checking = accounts.find((a) => a.account_id === 1)!
      expect(checking.daily.map((d) => d.balance)).toEqual([
        '500.00',
        '414.75',
        '414.75',
      ])
    })
  })
})

describe('ForecastView privacy mask forwarding', () => {
  it('hands the reactive mask flag to the chart and updates it on toggle', async () => {
    vi.mocked(getForecast).mockResolvedValue(forecast)
    const wrapper = mount(ForecastView)
    await flushPromises()

    const chart = wrapper.getComponent({ name: 'ForecastChart' })
    expect(chart.props('maskEnabled')).toBe(false)

    usePrivacyStore().toggleMask()
    await nextTick()

    expect(chart.props('maskEnabled')).toBe(true)
  })
})

describe('ForecastView chart click scrolls the grid (#0246)', () => {
  it("forwards the chart's clicked date to the grid's scrollToDate", async () => {
    vi.mocked(getForecast).mockResolvedValue(forecast)
    scrollToDate.mockClear()
    const wrapper = mount(ForecastView)
    await flushPromises()

    await wrapper.get('[data-test="stub-date-click"]').trigger('click')

    expect(scrollToDate).toHaveBeenCalledWith('2026-03-20')
  })
})

it('pins the date from grid and chart clicks, scrolling only for chart clicks', async () => {
  setActivePinia(createPinia())
  vi.mocked(getForecast).mockResolvedValue(forecast)
  scrollToDate.mockClear()
  const wrapper = mount(ForecastView)
  await flushPromises()
  const chart = wrapper.getComponent({ name: 'ForecastChart' })
  const grid = wrapper.getComponent({ name: 'ForecastGrid' })
  expect(chart.props('selectedDate')).toBeNull()

  grid.vm.$emit('date-click', '2026-03-15')
  await nextTick()
  expect(chart.props('selectedDate')).toBe('2026-03-15')
  expect(scrollToDate).not.toHaveBeenCalled()

  chart.vm.$emit('date-click', '2026-03-20')
  await nextTick()
  expect(chart.props('selectedDate')).toBe('2026-03-20')
  expect(scrollToDate).toHaveBeenCalledWith('2026-03-20')
})
