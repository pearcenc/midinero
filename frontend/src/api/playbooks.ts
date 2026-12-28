import { jsonInit, request } from './client'

export type PlaybookReference =
  | { kind: 'account'; account_id: number; generation?: string }
  | { kind: 'mcp_tool'; service_id: string; tool: string; revision: string }

export interface PlaybookBody {
  title: string
  aliases: string[]
  scope: string
  procedure: string[]
  success_checks: string[]
  pause_conditions: string[]
  references: PlaybookReference[]
}

export interface PlaybookRevision {
  id: string
  revision: number
  body: PlaybookBody
  source_session_id: number | null
  created_at: string
}

export interface Playbook extends PlaybookRevision {
  archived: boolean
  last_verified_revision: number | null
  last_verified_at: string | null
  reference_problems: (string | null)[]
}

export interface PlaybookDraft {
  id: string
  session_id: number
  source_turn_id: number
  playbook_id: string | null
  base_revision: number
  version: number
  body: PlaybookBody
  evidence: { ready: boolean; status: string; checks?: number }
  state: 'draft' | 'review' | 'saved' | 'cancelled'
  expires_at: string
  review_token: string | null
}

export interface PlaybookRecall {
  type: 'playbook_recalled'
  playbook_id: string
  revision: number
  title: string
  scope: string
  match: string
}

const library = '/api/settings/playbooks'
const drafts = (chat: number) => `/api/chat/sessions/${chat}/playbook-drafts`

export function listPlaybooks(query = ''): Promise<Playbook[]> {
  return request(`${library}?${new URLSearchParams({ query })}`)
}

export function playbookRevisions(id: string): Promise<PlaybookRevision[]> {
  return request(`${library}/${id}/revisions`)
}

export function playbookReferences(): Promise<
  { label: string; reference: PlaybookReference }[]
> {
  return request(`${library}/references`)
}

export function savePlaybook(
  body: PlaybookBody,
  base?: Playbook,
): Promise<PlaybookRevision> {
  return base
    ? request(
        `${library}/${base.id}`,
        jsonInit('PUT', {
          body,
          base_revision: base.revision,
          republish: base.archived,
        }),
      )
    : request(library, jsonInit('POST', body))
}

export function archivePlaybook(item: Playbook): Promise<void> {
  return request(`${library}/${item.id}?base_revision=${item.revision}`, {
    method: 'DELETE',
  })
}

export function listPlaybookDrafts(chat: number): Promise<PlaybookDraft[]> {
  return request(drafts(chat))
}

export function createPlaybookDraft(
  chat: number,
  sourceTurn?: number,
  targetPlaybookId?: string,
): Promise<PlaybookDraft> {
  return request(
    drafts(chat),
    jsonInit('POST', { source_turn_id: sourceTurn, playbook_id: targetPlaybookId }),
  )
}

export function reviewPlaybookDraft(
  draft: PlaybookDraft,
  body: PlaybookBody,
  confirmed: boolean,
): Promise<PlaybookDraft> {
  return request(
    `${drafts(draft.session_id)}/${draft.id}/review`,
    jsonInit('PUT', {
      version: draft.version,
      body,
      confirmed_outcome: confirmed,
    }),
  )
}

export function acceptPlaybookDraft(draft: PlaybookDraft): Promise<PlaybookRevision> {
  return request(
    `${drafts(draft.session_id)}/${draft.id}/accept`,
    jsonInit('POST', {
      version: draft.version,
      token: draft.review_token,
    }),
  )
}

export function cancelPlaybookDraft(draft: PlaybookDraft): Promise<void> {
  return request(`${drafts(draft.session_id)}/${draft.id}`, { method: 'DELETE' })
}

export function verifyPlaybookUse(chat: number, turn: number): Promise<void> {
  return request(`/api/chat/sessions/${chat}/turns/${turn}/verify-playbook`, {
    method: 'POST',
  })
}

export const PLAYBOOK_FIELDS = [
  ['title', 'Title'],
  ['aliases', 'Aliases'],
  ['scope', 'Scope'],
  ['procedure', 'Procedure'],
  ['success_checks', 'Success checks'],
  ['pause_conditions', 'Pause conditions'],
  ['references', 'References'],
] as const

export function displayPlaybookField(value: PlaybookBody[keyof PlaybookBody]): string {
  if (typeof value === 'string') return value
  return value
    .map((item) => {
      if (typeof item === 'string') return item
      return item.kind === 'account'
        ? `Account #${item.account_id}`
        : `${item.tool} · Registration ${item.service_id} · ${item.revision.slice(0, 8)}`
    })
    .join('\n')
}
