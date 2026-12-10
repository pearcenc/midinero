import { jsonInit, request } from './client'
import type {
  Account,
  AccountKind,
  HelocDetail,
  HelocSnapshot,
  HelocSnapshotSubmit,
  Identifier,
} from './types'

export async function listAccounts(): Promise<Account[]> {
  return request('/api/accounts')
}

export async function getAccount(id: number): Promise<Account> {
  return request(`/api/accounts/${id}`)
}

export async function createAccount(payload: {
  name: string
  kind: AccountKind
  institution_name?: string | null
  opening_balance?: string | null
  statement_close_day?: number | null
  payment_due_day?: number | null
  credit_limit?: string | null
  interest_rate?: string | null
}): Promise<Account> {
  return request('/api/accounts', jsonInit('POST', payload))
}

export async function updateAccount(
  id: number,
  payload: {
    name?: string
    institution_name?: string | null
    opening_balance?: string | null
    statement_close_day?: number | null
    payment_due_day?: number | null
    credit_limit?: string | null
    interest_rate?: string | null
  },
): Promise<Account> {
  return request(`/api/accounts/${id}`, jsonInit('PATCH', payload))
}

/**
 * The composed HELOC view (story #0179): the signed ledger balance, the pure
 * availability/utilization derivations, the current terms, and the latest
 * lender snapshot with its staleness verdict — each kept as its own source.
 */
export async function getHelocDetail(id: number): Promise<HelocDetail> {
  return request(`/api/accounts/${id}/heloc`)
}

/** Every dated lender snapshot for a HELOC, newest first. */
export async function listHelocSnapshots(id: number): Promise<HelocSnapshot[]> {
  return request(`/api/accounts/${id}/heloc/snapshots`)
}

/**
 * Record the current lender-reported figures (story #0178). The terms update in
 * place while the dated figures *append* a new snapshot, both in one
 * transaction — a rejected submission changes nothing.
 */
export async function saveHelocSnapshot(
  id: number,
  payload: HelocSnapshotSubmit,
): Promise<HelocDetail> {
  return request(`/api/accounts/${id}/heloc/snapshots`, jsonInit('POST', payload))
}

export async function deleteAccount(id: number): Promise<void> {
  return request(`/api/accounts/${id}`, { method: 'DELETE' })
}

export async function listIdentifiers(accountId: number): Promise<Identifier[]> {
  return request(`/api/accounts/${accountId}/identifiers`)
}

export async function createIdentifier(
  accountId: number,
  payload: {
    kind: Identifier['kind']
    routing_number?: string | null
    account_number: string
    institution_id?: string | null
  },
): Promise<Identifier> {
  return request(`/api/accounts/${accountId}/identifiers`, jsonInit('POST', payload))
}
