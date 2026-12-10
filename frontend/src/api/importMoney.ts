import { request } from './client'
import type { MoneyImportPreview, MoneyImportSummary, MoneyImportStatus } from './types'

/**
 * Import-from-Microsoft-Money client (Phase 4).
 *
 * Parse uploads the `.mny` + decryption password (used only server-side, inside
 * the JVM env — never returned or persisted) and returns a read-only preview
 * keyed by a short-lived `parse_id`. Commit uses native category labels unless
 * an explicit source mapping is supplied. The server resolves accounts
 * automatically (reuse a same-named app account, else create).
 */
export async function parseMoneyImport(
  file: File,
  password: string,
): Promise<MoneyImportPreview> {
  const form = new FormData()
  form.append('file', file)
  form.append('password', password)
  return request('/api/import-money/parse', { method: 'POST', body: form })
}

export async function commitMoneyImport(
  parseId: string,
  labelMapping?: Record<string, string | null>,
): Promise<MoneyImportSummary> {
  return request('/api/import-money/commit', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ parse_id: parseId, label_mapping: labelMapping }),
  })
}

export function getMoneyImportStatus(): Promise<MoneyImportStatus> {
  return request('/api/import-money/status')
}
