import { jsonInit, request } from './client'
import type {
  LedgerSearchBulkLabelRequest,
  LedgerSearchLabelSelection,
  LedgerSearchPage,
  LedgerSearchQuery,
  LedgerSearchSelection,
} from './types'

/**
 * Search ledger rows server-side across one account (or all) with filters
 * (feature #0069). See `GET /api/ledger/search`.
 */
export async function searchLedger(
  query: LedgerSearchQuery = {},
): Promise<LedgerSearchPage> {
  const params = new URLSearchParams()
  if (query.q) params.set('q', query.q)
  if (query.account_id != null) params.set('account_id', String(query.account_id))
  if (query.date_from) params.set('date_from', query.date_from)
  if (query.date_to) params.set('date_to', query.date_to)
  if (query.amount_min) params.set('amount_min', query.amount_min)
  if (query.amount_max) params.set('amount_max', query.amount_max)
  if (query.kind) params.set('kind', query.kind)
  if (query.label) params.set('label', query.label)
  if (query.label_scope !== undefined)
    params.set('label_scope', String(query.label_scope))
  if (query.budget_direction) params.set('budget_direction', query.budget_direction)
  if (query.before) params.set('before', query.before)
  params.set('limit', String(query.limit ?? 100))
  return request(`/api/ledger/search?${params.toString()}`)
}

export async function bulkSetSearchLabel(
  body: LedgerSearchBulkLabelRequest,
): Promise<{ updated_count: number }> {
  return request('/api/ledger/search/bulk-label', jsonInit('POST', body))
}

export async function getSearchLabelSelection(
  body: LedgerSearchSelection,
): Promise<LedgerSearchLabelSelection> {
  return request('/api/ledger/search/label-selection', jsonInit('POST', body))
}
