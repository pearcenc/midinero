import { jsonInit, request } from './client'

import type {
  AgentToolSettings,
  ApplicationSettings,
  CodexLogin,
  CodexStatus,
  MemoryPage,
  ModelCatalog,
  ModelEndpointInput,
  ModelSources,
  SettingValue,
  SystemConfiguration,
} from './types'

export function getAgentToolSettings(): Promise<AgentToolSettings> {
  return request('/api/settings/agent-tools')
}

export function updateAgentToolSettings(
  updates: Partial<
    Pick<AgentToolSettings, 'query_financial_data_enabled' | 'sandbox_backend'>
  >,
): Promise<AgentToolSettings> {
  return request('/api/settings/agent-tools', jsonInit('PATCH', updates))
}

/**
 * The runtime-editable settings, each with its value, default, and bounds
 * (#0198). Nothing here is hardcoded in the client: the server publishes the
 * defaults and the constraints so the two cannot drift apart.
 */
export function getApplicationSettings(): Promise<ApplicationSettings> {
  return request('/api/settings/application')
}

/** A partial write. The server validates every value and rejects atomically. */
export function updateApplicationSettings(
  updates: Record<string, SettingValue>,
): Promise<ApplicationSettings> {
  return request('/api/settings/application', jsonInit('PATCH', updates))
}

/** The models the Codex provider serves, for the model and effort selects (#0330). */
export function getModelCatalog(): Promise<ModelCatalog> {
  return request('/api/settings/models')
}

export function getCodexStatus(): Promise<CodexStatus> {
  return request('/api/settings/codex/status')
}

export function startCodexLogin(): Promise<CodexLogin> {
  return request('/api/settings/codex/login', { method: 'POST' })
}

export function cancelCodexLogin(): Promise<CodexStatus> {
  return request('/api/settings/codex/login', { method: 'DELETE' })
}

export function getModelSources(): Promise<ModelSources> {
  return request('/api/settings/providers')
}

export function createModelEndpoint(
  input: ModelEndpointInput,
): Promise<{ id: string }> {
  return request('/api/settings/providers', jsonInit('POST', input))
}

export function updateModelEndpoint(
  id: string,
  input: ModelEndpointInput,
): Promise<ModelSources> {
  return request(`/api/settings/providers/${id}`, jsonInit('PUT', input))
}

export function deleteModelEndpoint(id: string): Promise<ModelSources> {
  return request(`/api/settings/providers/${id}`, { method: 'DELETE' })
}

export function selectModelSource(source: string): Promise<ModelSources> {
  return request('/api/settings/provider-selection', jsonInit('PUT', { source }))
}

export function replaceModelToken(
  id: string,
  token: string,
): Promise<{ token_configured: boolean }> {
  return request(`/api/settings/providers/${id}/token`, jsonInit('PUT', { token }))
}

export function deleteModelToken(id: string): Promise<{ token_configured: boolean }> {
  return request(`/api/settings/providers/${id}/token`, { method: 'DELETE' })
}

/** Every non-secret setting with its source, read live on each visit (#0202). */
export function getSystemConfiguration(): Promise<SystemConfiguration> {
  return request('/api/settings/system')
}

/** One bounded page of the agent's remembered memories, newest first (#0203). */
export function getMemories(limit: number, offset: number): Promise<MemoryPage> {
  return request(`/api/settings/memories?limit=${limit}&offset=${offset}`)
}

export interface McpStatus {
  available: boolean
  configured: boolean
  generation: string | null
}

export function getMcpStatus(): Promise<McpStatus> {
  return request<McpStatus>('/api/settings/mcp')
}

export function issueMcpToken(
  generation: string | null,
): Promise<McpStatus & { generation: string; token: string }> {
  const init = jsonInit('POST', { generation })
  return request('/api/settings/mcp/token', {
    ...init,
    headers: { ...init.headers, 'X-Midinero-Settings': '1' },
  })
}

export interface ChatMcpServiceInput {
  name: string
  url: string
  transport: 'streamable_http' | 'sse'
  tools: string[]
  enabled: boolean
  capture_downloads?: boolean
}

export interface ChatMcpService extends ChatMcpServiceInput {
  id: string
}

const chatMcpPath = '/api/settings/chat-mcp'

export function listChatMcpServices(): Promise<ChatMcpService[]> {
  return request(chatMcpPath)
}

export function saveChatMcpService(
  service: ChatMcpServiceInput,
  id?: string,
): Promise<ChatMcpService> {
  return id
    ? request(`${chatMcpPath}/${id}`, jsonInit('PUT', service))
    : request(chatMcpPath, jsonInit('POST', service))
}

export function discoverChatMcpTools(service: ChatMcpServiceInput): Promise<string[]> {
  return request(`${chatMcpPath}/discover`, jsonInit('POST', service))
}

export function deleteChatMcpService(id: string): Promise<void> {
  return request(`${chatMcpPath}/${id}`, { method: 'DELETE' })
}
