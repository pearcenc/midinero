import { jsonInit, request } from './client'

export type RenderDiagnostic = {
  level: 'error' | 'warn'
  kind: string
  message: string
  line?: number
  column?: number
}
export type ReportFinding = {
  level: 'block' | 'warn'
  rule: string
  line: number
  message: string
}
export type ReportRevision = {
  report_id: number
  revision: number
  bytes: number
  title: string | null
  review_findings: ReportFinding[]
  render_status: string
  render_diagnostics: RenderDiagnostic[] | null
  revisions: { revision: number; title: string | null; render_status: string }[]
}
const base = (id: number) => `/api/chat/sessions/${id}/report`
export async function getSessionReport(id: number): Promise<ReportRevision | null> {
  const response = await fetch(base(id))
  if (response.status === 404) return null
  if (!response.ok) throw new Error('Could not load the report')
  return response.json() as Promise<ReportRevision>
}
export const getReportRevision = (id: number, revision: number) =>
  request<ReportRevision>(`${base(id)}/revisions/${revision}`)
export const getReportSource = (id: number, revision: number) =>
  request<{ content: string; revision: number }>(
    `${base(id)}/revisions/${revision}/source`,
  )
export const postRenderResult = (
  id: number,
  revision: number,
  diagnostics: RenderDiagnostic[],
  navigated = false,
) =>
  request<{ status: string }>(
    `${base(id)}/revisions/${revision}/render`,
    jsonInit('POST', { diagnostics, navigated }),
  )
export const reportFrameUrl = (
  id: number,
  revision: number,
  channel: string,
  masked: boolean,
) => `${base(id)}/revisions/${revision}/frame?channel=${channel}&mask=${masked}`
