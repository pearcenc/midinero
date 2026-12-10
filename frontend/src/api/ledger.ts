import { jsonInit, request } from './client'
import type { EntryKind, LedgerEntry, LedgerPage } from './types'

export interface LedgerMutation {
  date?: string
  amount?: string
  kind?: EntryKind
  payee?: string | null
  memo?: string | null
  check_num?: string | null
  /** To account for a transfer create/update (issue #0037). */
  label_id?: number | null
  to_account_id?: number | null
}

export interface LedgerEntryDraft {
  date: string
  amount: string
  kind: EntryKind
  payee?: string | null
  memo?: string | null
  check_num?: string | null
  label_id?: number | null
  to_account_id?: number | null
}

export interface LedgerPageQuery {
  /** Fetch rows strictly older than this cursor. */
  before?: string | null
  /** Fetch rows strictly newer than this cursor. */
  after?: string | null
  limit?: number
}

export async function fetchLedger(
  accountId: number,
  query: LedgerPageQuery = {},
): Promise<LedgerPage> {
  const params = new URLSearchParams()
  if (query.before) params.set('before', query.before)
  if (query.after) params.set('after', query.after)
  params.set('limit', String(query.limit ?? 40))
  return request(`/api/accounts/${accountId}/ledger?${params.toString()}`)
}

export async function createLedgerEntry(
  accountId: number,
  payload: LedgerEntryDraft,
): Promise<LedgerEntry> {
  return request(`/api/accounts/${accountId}/ledger`, jsonInit('POST', payload))
}

export async function updateLedgerEntry(
  accountId: number,
  entryId: number,
  payload: LedgerMutation,
): Promise<LedgerEntry> {
  return request(
    `/api/accounts/${accountId}/ledger/${entryId}`,
    jsonInit('PATCH', payload),
  )
}

export async function deleteLedgerEntry(
  accountId: number,
  entryId: number,
): Promise<void> {
  return request(`/api/accounts/${accountId}/ledger/${entryId}`, {
    method: 'DELETE',
  })
}

// ---- reconciliation (Phase 6) ------------------------------------------------

export async function acceptReconciliation(
  accountId: number,
  entryId: number,
): Promise<LedgerEntry> {
  return request(`/api/accounts/${accountId}/ledger/${entryId}/reconcile/accept`, {
    method: 'POST',
  })
}

export async function rejectReconciliation(
  accountId: number,
  entryId: number,
): Promise<LedgerEntry> {
  return request(`/api/accounts/${accountId}/ledger/${entryId}/reconcile/reject`, {
    method: 'POST',
  })
}

/** Undo an accepted match: the occurrence is unpaid again (#0428). */
export async function unmatchReconciliation(
  accountId: number,
  entryId: number,
): Promise<LedgerEntry> {
  return request(`/api/accounts/${accountId}/ledger/${entryId}/reconcile/unmatch`, {
    method: 'POST',
  })
}

export async function matchReconciliation(
  accountId: number,
  entryId: number,
  itemId: number,
): Promise<LedgerEntry> {
  return request(
    `/api/accounts/${accountId}/ledger/${entryId}/reconcile/match`,
    jsonInit('POST', { item_id: itemId }),
  )
}

// ---- manual-entry reconciliation (issue #0035) -------------------------------

export async function acceptManualMatch(
  accountId: number,
  entryId: number,
): Promise<LedgerEntry> {
  return request(
    `/api/accounts/${accountId}/ledger/${entryId}/reconcile/manual-accept`,
    { method: 'POST' },
  )
}

export async function unmatchManualMatch(
  accountId: number,
  entryId: number,
): Promise<LedgerEntry> {
  return request(
    `/api/accounts/${accountId}/ledger/${entryId}/reconcile/manual-unmatch`,
    { method: 'POST' },
  )
}
