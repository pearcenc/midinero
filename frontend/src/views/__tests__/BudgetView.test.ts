import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import BudgetView from '@/views/BudgetView.vue'
import { getBudget, type BudgetResponse } from '@/api/budget'
import { listLabels, updateLabelSpendingVisibility } from '@/api/recurring'
import BudgetChart from '@/components/BudgetChart.vue'
import { usePrivacyStore } from '@/stores/privacy'
import { useLedgerSearchStore } from '@/stores/ledgerSearch'
const { push } = vi.hoisted(() => ({ push: vi.fn() }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))
vi.mock('@/api/budget', () => ({ getBudget: vi.fn() }))
vi.mock('@/api/recurring', () => ({
  listLabels: vi.fn(),
  updateLabelSpendingVisibility: vi.fn(),
}))
const response: BudgetResponse = {
  as_of: '2026-10-15',
  start: '2026-09-01',
  end: '2026-09-30',
  reference_start: '2026-10-15',
  reference_end: '2027-10-14',
  label_filter: null,
  rows: [
    {
      direction: 'outflow',
      label_id: 1,
      label_name: 'Household',
      color: '#112233',
      reference_amount: '1200.00',
      planned: '98.63',
      actual: '80.00',
      variance: '-18.63',
      actual_count: 1,
    },
  ],
  outflows: { planned: '98.63', actual: '80.00', variance: '-18.63' },
  inflows: { planned: '0.00', actual: '0.00', variance: '0.00' },
  one_time: [
    {
      item_id: 3,
      label_id: 1,
      payee: 'One-time purchase',
      direction: 'outflow',
      due_date: '2026-11-15',
      amount: '600.00',
    },
    {
      item_id: 4,
      label_id: null,
      payee: 'One-time income',
      direction: 'inflow',
      due_date: '2026-12-01',
      amount: '100.00',
    },
  ],
  exceptions: [
    {
      item_id: 2,
      payee: 'Synthetic bill',
      direction: 'outflow',
      label_id: 1,
      reasons: ['finite_series'],
      due_date: '2026-10-15',
      remaining_count: 2,
      reference_occurrences: 2,
      reference_amount: '50.00',
    },
  ],
}
beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date(2026, 9, 16, 12))
  setActivePinia(createPinia())
  vi.clearAllMocks()
  vi.mocked(getBudget).mockResolvedValue(response)
  vi.mocked(listLabels).mockResolvedValue([
    { id: 1, name: 'Household', color: '#112233', usage: 1, spending_visible: true },
  ])
})
afterEach(() => {
  vi.useRealTimers()
})
function render() {
  return mount(BudgetView, {
    global: { stubs: { TitleBarActions: true, RouterLink: true } },
  })
}
it('uses the compact spending-only layout and unchanged API values', async () => {
  const view = render()
  await flushPromises()
  expect(view.findAllComponents(BudgetChart)).toHaveLength(1)
  expect(view.get('.controls .legend').text()).toBe('BudgetedActual')
  expect(view.get('[data-test="budget-range"]').attributes('aria-label')).toBe('Period')
  expect(view.getComponent(BudgetChart).props('rows')).toEqual([
    {
      label_id: 1,
      name: 'Household',
      color: '#112233',
      budgeted: '98.63',
      actual: '80.00',
    },
  ])
  for (const hook of [
    'budget-start',
    'budget-end',
    'budget-label',
    'budget-apply',
    'budget-basis',
    'budget-exceptions',
    'budget-totals',
    'budget-row',
  ]) {
    expect(view.find(`[data-test="${hook}"]`).exists()).toBe(false)
  }
  expect(view.get('[data-test="choose-budget-labels"]').text()).toBe(
    'Choose labels (1)',
  )
  expect(view.get('[data-test="budget-one-time"]').text()).toContain('$600.00')
  expect(view.text()).not.toContain('One-time income')
  expect(view.text()).not.toContain('Finite series')
  expect(view.get('[data-test="budget-note"]').text()).toBe(
    'Budgeted is the daily average of current bills for the next 12 months, multiplied by the days in this period.',
  )
  const search = useLedgerSearchStore()
  search.filters.q = 'stale search'
  view.getComponent(BudgetChart).vm.$emit('select', { label_id: 1 })
  await flushPromises()
  expect(search.filters).toMatchObject({
    q: '',
    dateRange: 'custom',
    dateFrom: response.start,
    dateTo: response.end,
    labelScope: '1',
    budgetDirection: 'outflow',
  })
  expect(push).toHaveBeenCalledWith({ name: 'ledger-search' })
  view.getComponent(BudgetChart).vm.$emit('select', { label_id: null })
  await flushPromises()
  expect(search.filters.labelScope).toBe('unlabelled')
  view.unmount()
})
it('masks the chart and compact one-time bill list', async () => {
  usePrivacyStore().maskEnabled = true
  const view = render()
  await flushPromises()
  expect(view.getComponent(BudgetChart).props('maskEnabled')).toBe(true)
  expect(view.get('[data-test="budget-one-time"]').text()).toContain('$X,XXX.XX')
  expect(view.text()).not.toContain('600.00')
  view.unmount()
})
it('supports past-period presets and custom bounds', async () => {
  const view = render()
  await flushPromises()
  expect(getBudget).toHaveBeenLastCalledWith('2026-07-19', '2026-10-16')
  for (const [preset, start] of [
    ['30_days', '2026-09-17'],
    ['year_to_date', '2026-01-01'],
    ['12_months', '2025-10-16'],
  ]) {
    await view.get(`[data-test="budget-range-${preset}"]`).trigger('click')
    await flushPromises()
    expect(getBudget).toHaveBeenLastCalledWith(start, '2026-10-16')
  }
  expect(view.findAll('.span-btn')).toHaveLength(5)
  await view.get('[data-test="budget-range-custom"]').trigger('click')
  await flushPromises()
  await view.get('[data-test="budget-custom-start"]').setValue('2026-09-01')
  await view.get('[data-test="budget-custom-end"]').setValue('2026-09-30')
  await flushPromises()
  expect(getBudget).toHaveBeenLastCalledWith('2026-09-01', '2026-09-30')
  expect(view.get('[data-test="budget-custom-end"]').attributes('max')).toBe(
    '2026-10-16',
  )
  const calls = vi.mocked(getBudget).mock.calls.length
  for (const invalidEnd of ['2026-10-17', '2026-08-31', '']) {
    await view.get('[data-test="budget-custom-end"]').setValue(invalidEnd)
    await flushPromises()
    expect(getBudget).toHaveBeenCalledTimes(calls)
    expect(view.get('[data-test="budget-error"]').text()).toContain('today or earlier')
    expect(view.findComponent(BudgetChart).exists()).toBe(false)
  }
  view.unmount()
})
it('persists spending label choices, keeps unlabelled visible, and leaves income-only preferences alone', async () => {
  vi.mocked(listLabels).mockResolvedValue([
    { id: 1, name: 'Household', color: '#112233', usage: 1, spending_visible: true },
    { id: 2, name: 'Income', color: '#445566', usage: 1, spending_visible: true },
  ])
  vi.mocked(getBudget).mockResolvedValue({
    ...response,
    rows: [
      ...response.rows,
      { ...response.rows[0], label_id: null, label_name: 'Unlabelled', actual: '7.00' },
      { ...response.rows[0], direction: 'inflow', label_id: 2, label_name: 'Income' },
    ],
  })
  const view = render()
  await flushPromises()
  await view.get('[data-test="choose-budget-labels"]').trigger('click')
  await flushPromises()
  expect(view.get('[data-test="budget-label-modal"]').attributes('role')).toBe('dialog')
  expect(view.find('[data-test="budget-label-choice-null"]').exists()).toBe(false)
  expect(view.find('[data-test="budget-label-choice-2"]').exists()).toBe(false)
  await view.get('[data-test="budget-label-choice-1"]').setValue(false)
  vi.mocked(updateLabelSpendingVisibility).mockRejectedValueOnce(
    new Error('Save failed'),
  )
  await view.get('[data-test="confirm-budget-labels"]').trigger('click')
  await flushPromises()
  expect(view.get('[data-test="budget-label-error"]').text()).toContain('Save failed')
  expect(view.getComponent(BudgetChart).props('selectedLabelIds')).toEqual([1])
  vi.mocked(updateLabelSpendingVisibility).mockResolvedValueOnce([
    { id: 1, name: 'Household', color: '#112233', spending_visible: false },
  ])
  await view.get('[data-test="confirm-budget-labels"]').trigger('click')
  await flushPromises()
  expect(updateLabelSpendingVisibility).toHaveBeenLastCalledWith([
    { id: 1, spending_visible: false },
  ])
  expect(view.find('[data-test="budget-label-modal"]').exists()).toBe(false)
  expect(view.getComponent(BudgetChart).props('selectedLabelIds')).toEqual([])
  expect(
    view
      .getComponent(BudgetChart)
      .props('rows')
      .some((r: { label_id: number | null }) => r.label_id === null),
  ).toBe(true)
  view.unmount()
})
it('cancels without a write, hides empty one-time sections, and clears stale charts on errors', async () => {
  vi.mocked(getBudget).mockResolvedValue({ ...response, one_time: [] })
  const view = render()
  await flushPromises()
  expect(view.find('[data-test="budget-one-time"]').exists()).toBe(false)
  await view.get('[data-test="choose-budget-labels"]').trigger('click')
  await view.get('[data-test="budget-label-choice-1"]').setValue(false)
  await view.get('[data-test="cancel-budget-labels"]').trigger('click')
  await flushPromises()
  expect(updateLabelSpendingVisibility).not.toHaveBeenCalled()
  vi.mocked(getBudget).mockRejectedValueOnce(new Error('Request failed'))
  await view.get('[data-test="budget-range-30_days"]').trigger('click')
  await flushPromises()
  expect(view.get('[data-test="budget-error"]').text()).toContain('Request failed')
  expect(view.findComponent(BudgetChart).exists()).toBe(false)
  view.unmount()
})
it('ignores stale period responses and reloads after financial writes', async () => {
  const { useDataSyncStore } = await import('@/stores/dataSync')
  let finish!: (value: BudgetResponse) => void
  vi.mocked(getBudget).mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finish = resolve
      }),
  )
  const view = render()
  await flushPromises()
  await view.get('[data-test="budget-range-30_days"]').trigger('click')
  await flushPromises()
  finish({ ...response, rows: [] })
  await flushPromises()
  expect(view.getComponent(BudgetChart).props('rows')).toHaveLength(1)
  const calls = vi.mocked(getBudget).mock.calls.length
  useDataSyncStore().budgetRevision++
  await flushPromises()
  expect(getBudget).toHaveBeenCalledTimes(calls + 1)
  view.unmount()
})
