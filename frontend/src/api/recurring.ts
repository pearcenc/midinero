/**
 * Typed API wrappers for the Bills & Deposits feature: payees, labels, and
 * recurring series. Amounts arrive as JSON-safe decimal strings (see money.ts).
 */
import { jsonInit, request } from './client'
import type {
  FrequencyOption,
  OccurrenceAmountEdit,
  OverrideImpact,
  Payee,
  RecurringGridRow,
  RecurringKind,
  RecurringOccurrences,
  Label,
  LabelWithUsage,
} from './types'

// ---- payees ----------------------------------------------------------------

export async function listPayees(q?: string): Promise<Payee[]> {
  const query = q ? `?q=${encodeURIComponent(q)}` : ''
  return request(`/api/payees${query}`)
}

export async function createPayee(name: string): Promise<Payee> {
  return request('/api/payees', jsonInit('POST', { name }))
}

// ---- labels ----------------------------------------------------------------

export async function listLabels(q?: string): Promise<LabelWithUsage[]> {
  const query = q ? `?q=${encodeURIComponent(q)}` : ''
  return request(`/api/labels${query}`)
}

export async function createLabel(name: string, color?: string): Promise<Label> {
  return request('/api/labels', jsonInit('POST', { name, color }))
}

export async function updateLabelColor(id: number, color: string): Promise<Label> {
  return request(`/api/labels/${id}`, jsonInit('PATCH', { color }))
}

export async function updateLabelSpendingVisibility(
  labels: Array<{ id: number; spending_visible: boolean }>,
): Promise<Label[]> {
  return request('/api/labels/spending-visibility', jsonInit('PUT', { labels }))
}

export async function deleteLabel(id: number): Promise<void> {
  await request(`/api/labels/${id}`, { method: 'DELETE' })
}

// ---- recurring -------------------------------------------------------------

export interface RecurringPayload {
  to_account_id?: number | null
  budget_only?: boolean
  kind: RecurringKind
  payee_id?: number | null
  account_id: number
  amount: string
  frequency: string
  next_date: string
  remaining_count?: number | null
  memo?: string | null
  label_id?: number | null
}

export type RecurringSkipMode = 'earliest' | 'overdue'

export interface RecurringEnterPayload {
  account_id: number
  date: string
  amount: string
  payee_id?: number | null
  memo?: string | null
  check_num?: string | null
  label_id?: number | null
}

export async function listRecurring(): Promise<RecurringGridRow[]> {
  return request('/api/recurring')
}

export async function listFrequencies(): Promise<FrequencyOption[]> {
  return request('/api/recurring/frequencies')
}

export async function getRecurring(id: number): Promise<RecurringGridRow> {
  return request(`/api/recurring/${id}`)
}

export async function createRecurring(
  payload: RecurringPayload,
): Promise<RecurringGridRow> {
  return request('/api/recurring', jsonInit('POST', payload))
}

export async function updateRecurring(
  id: number,
  payload: Partial<RecurringPayload> & { active?: boolean },
): Promise<RecurringGridRow> {
  return request(`/api/recurring/${id}`, jsonInit('PATCH', payload))
}

export async function deleteRecurring(id: number): Promise<void> {
  return request(`/api/recurring/${id}`, { method: 'DELETE' })
}

export async function skipRecurring(
  id: number,
  mode: RecurringSkipMode,
): Promise<RecurringGridRow> {
  return request(`/api/recurring/${id}/skip`, jsonInit('POST', { mode }))
}

export async function enterRecurring(
  id: number,
  payload: RecurringEnterPayload,
): Promise<RecurringGridRow> {
  return request(`/api/recurring/${id}/enter`, jsonInit('POST', payload))
}

// ---- per-occurrence amounts (#0319) ----------------------------------------

export async function listOccurrences(id: number): Promise<RecurringOccurrences> {
  return request(`/api/recurring/${id}/occurrences`)
}

export async function setOccurrenceAmounts(
  id: number,
  overrides: OccurrenceAmountEdit[],
): Promise<RecurringOccurrences> {
  return request(`/api/recurring/${id}/occurrences`, jsonInit('PUT', { overrides }))
}

export interface ScheduleProposal {
  next_date: string
  frequency: string
  remaining_count: number | null
}

export async function getOverrideImpact(
  id: number,
  proposal: ScheduleProposal,
): Promise<OverrideImpact> {
  const params = new URLSearchParams({
    next_date: proposal.next_date,
    frequency: proposal.frequency,
  })
  if (proposal.remaining_count != null) {
    params.set('remaining_count', String(proposal.remaining_count))
  }
  return request(`/api/recurring/${id}/override-impact?${params.toString()}`)
}
