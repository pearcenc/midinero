import { request } from './client'
import type { ImportPreview, ImportSummary } from './types'

/** A statement the user dropped into a chat, imported by its upload id (#0417). */
export interface ChatUploadSource {
  chatSessionId: number
  uploadId: number
}

export type ImportSource = File | ChatUploadSource

function sourceForm(source: ImportSource): FormData {
  const form = new FormData()
  if (source instanceof File) {
    form.append('file', source)
  } else {
    form.append('chat_session_id', String(source.chatSessionId))
    form.append('upload_id', String(source.uploadId))
  }
  return form
}

export async function parseImport(source: ImportSource): Promise<ImportPreview> {
  return request('/api/import/parse', { method: 'POST', body: sourceForm(source) })
}

export async function commitImport(
  source: ImportSource,
  accountId: number,
): Promise<ImportSummary> {
  const form = sourceForm(source)
  form.append('account_id', String(accountId))
  return request('/api/import', { method: 'POST', body: form })
}
