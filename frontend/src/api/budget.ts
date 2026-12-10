import { request } from './client'

export interface BudgetRow {
  direction: 'outflow' | 'inflow'
  label_id: number | null
  label_name: string
  color: string | null
  reference_amount: string
  planned: string
  actual: string
  variance: string
  actual_count: number
}
export interface BudgetTotals {
  planned: string
  actual: string
  variance: string
}
export interface BudgetResponse {
  as_of: string
  start: string
  end: string
  reference_start: string
  reference_end: string
  label_filter: number | 'unlabelled' | null
  rows: BudgetRow[]
  one_time: {
    item_id: number
    label_id: number | null
    payee: string
    direction: 'outflow' | 'inflow'
    due_date: string
    amount: string
  }[]
  outflows: BudgetTotals
  inflows: BudgetTotals
  exceptions: {
    item_id: number
    payee: string
    direction: 'outflow' | 'inflow'
    label_id: number | null
    reasons: ('one_time' | 'finite_series' | 'overdue_pending')[]
    due_date: string | null
    remaining_count: number | null
    reference_occurrences: number
    reference_amount: string
  }[]
}
export function getBudget(
  start?: string,
  end?: string,
  label?: number | 'unlabelled',
): Promise<BudgetResponse> {
  const params = new URLSearchParams()
  if (start) params.set('start', start)
  if (end) params.set('end', end)
  if (label !== undefined) params.set('label', String(label))
  return request(`/api/budget?${params}`)
}
