import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { AgentToolSettings, SettingDescriptor } from '@/api/types'
import SettingsView from '@/views/SettingsView.vue'
import { getMoneyImportStatus } from '@/api/importMoney'
vi.mock('@/api/importMoney', () => ({ getMoneyImportStatus: vi.fn() }))
import { useDataSyncStore } from '@/stores/dataSync'
import { useIdentityStore } from '@/stores/identity'
import { createLabel, deleteLabel, listLabels, updateLabelColor } from '@/api/recurring'
import {
  getAgentToolSettings,
  getApplicationSettings,
  getModelCatalog,
  getCodexStatus,
  getModelSources,
  getMcpStatus,
  listChatMcpServices,
  issueMcpToken,
  createModelEndpoint,
  selectModelSource,
  getSystemConfiguration,
  updateAgentToolSettings,
  updateApplicationSettings,
} from '@/api/settings'

vi.mock('@/api/recurring', () => ({
  listLabels: vi.fn(),
  createLabel: vi.fn(),
  updateLabelColor: vi.fn(),
  deleteLabel: vi.fn(),
}))
vi.mock('@/api/settings', () => ({
  getAgentToolSettings: vi.fn(),
  updateAgentToolSettings: vi.fn(),
  getApplicationSettings: vi.fn(),
  updateApplicationSettings: vi.fn(),
  getSystemConfiguration: vi.fn(),
  getModelCatalog: vi.fn(),
  getCodexStatus: vi.fn(),
  startCodexLogin: vi.fn(),
  cancelCodexLogin: vi.fn(),
  getModelSources: vi.fn(),
  getMcpStatus: vi.fn(),
  listChatMcpServices: vi.fn(),
  issueMcpToken: vi.fn(),
  createModelEndpoint: vi.fn(),
  updateModelEndpoint: vi.fn(),
  deleteModelEndpoint: vi.fn(),
  selectModelSource: vi.fn(),
  replaceModelToken: vi.fn(),
  deleteModelToken: vi.fn(),
}))

const defaultAgentTools: AgentToolSettings = {
  query_financial_data_enabled: true,
  query_financial_data_available: true,
  query_financial_data_unavailable_reason: null,
  sandbox_backend: 'pyodide',
  sandbox_backend_effective: 'pyodide',
  sandbox_backends: [
    { backend: 'pyodide', available: true, unavailable_reason: null, host: 'deno' },
    {
      backend: 'pyvisor',
      available: false,
      unavailable_reason:
        'No Pyvisor server is configured (MIDINERO_PYVISOR_BASE_URL).',
      host: null,
    },
  ],
}

/** A descriptor shaped exactly as the backend registry publishes one (#0198). */
function descriptor(over: Partial<SettingDescriptor> = {}): SettingDescriptor {
  return {
    name: 'chat_model',
    label: 'Chat model',
    group: 'ai',
    kind: 'text',
    value: 'gpt-5.1-codex',
    default: '',
    help: 'The model that answers a chat turn.',
    scope: 'app',
    units: null,
    minimum: null,
    maximum: null,
    exclusive_minimum: false,
    allow_empty: false,
    empty_means: null,
    editable: true,
    write_gated: false,
    ...over,
  }
}

const timezoneSetting = descriptor({
  name: 'local_timezone',
  label: 'Local timezone',
  group: 'general',
  kind: 'timezone',
  value: 'America/New_York',
  default: 'America/New_York',
  scope: 'file',
  write_gated: true,
})

const ownedCodexSetting = descriptor({
  name: 'codex_home_owned',
  label: 'Use a midinero-owned Codex profile',
  kind: 'boolean',
  value: false,
  default: false,
  write_gated: true,
})

const effortSetting = descriptor({
  name: 'chat_reasoning_effort',
  label: 'Chat reasoning effort',
  value: '',
  default: '',
  allow_empty: true,
  empty_means: "Use the provider's default",
})

const searchSetting = descriptor({
  name: 'web_search_live',
  label: 'Live web search',
  kind: 'boolean',
  value: true,
  default: true,
})

const heartbeatSetting = descriptor({
  name: 'chat_sse_heartbeat_seconds',
  label: 'SSE heartbeat',
  group: 'advanced',
  kind: 'seconds',
  value: '15',
  default: '15',
  units: 'seconds',
  minimum: '0',
  maximum: '300',
  exclusive_minimum: true,
})

const allSettings = [
  timezoneSetting,
  descriptor({
    name: 'desktop_port',
    label: 'Localhost port',
    group: 'general',
    kind: 'integer',
    value: 0,
    default: 0,
    minimum: '0',
    maximum: '65535',
    write_gated: true,
  }),
  descriptor({
    name: 'desktop_token_required',
    label: 'Require localhost access token',
    group: 'general',
    kind: 'boolean',
    value: true,
    default: true,
    write_gated: true,
  }),
  ownedCodexSetting,
  descriptor(),
  effortSetting,
  searchSetting,
  heartbeatSetting,
]

function mountView() {
  return mount(SettingsView, {
    global: {
      plugins: [createPinia()],
      stubs: { RouterLink: RouterLinkStub, teleport: true },
    },
  })
}

type Wrapper = ReturnType<typeof mountView>

/** Settings shows one panel at a time (#0196); open the one under test. */
async function openTab(
  wrapper: Wrapper,
  key:
    | 'general'
    | 'models'
    | 'ai'
    | 'chat-mcp'
    | 'advanced'
    | 'imports'
    | 'labels'
    | 'system',
) {
  await wrapper.get(`[data-test="settings-tab-${key}"]`).trigger('click')
  await flushPromises()
}

describe('SettingsView', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetAllMocks()
    vi.mocked(getMoneyImportStatus).mockResolvedValue({
      imported: false,
      filename: null,
      imported_at: null,
      summary: null,
    })
    vi.mocked(listLabels).mockResolvedValue([])
    vi.mocked(getAgentToolSettings).mockResolvedValue(defaultAgentTools)
    vi.mocked(listChatMcpServices).mockResolvedValue([])
    vi.mocked(getMcpStatus).mockResolvedValue({
      available: false,
      configured: false,
      generation: null,
    })
    vi.mocked(getApplicationSettings).mockResolvedValue({ settings: allSettings })
    vi.mocked(getCodexStatus).mockResolvedValue({
      state: 'signed_out',
      mode: 'none',
      reason: null,
      code_expires_at: null,
    })
    vi.mocked(getModelSources).mockResolvedValue({
      active_source: 'codex',
      endpoints: [],
    })
    vi.mocked(getSystemConfiguration).mockResolvedValue({ settings: [], derived: [] })
  })

  it('switches to the owned Codex home and refreshes the model list', async () => {
    vi.mocked(updateApplicationSettings).mockResolvedValue({
      settings: allSettings.map((setting) =>
        setting.name === 'codex_home_owned' ? { ...setting, value: true } : setting,
      ),
    })
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'models')
    const input = wrapper.get('[data-test="configuration-custom-codex"]')
    expect((input.element as HTMLInputElement).checked).toBe(false)
    expect(wrapper.find('[data-test="codex-panel"]').exists()).toBe(false)
    await input.setValue()
    await flushPromises()
    expect(updateApplicationSettings).toHaveBeenCalledWith({ codex_home_owned: true })
    expect(getModelCatalog).toHaveBeenCalledTimes(2)
    expect((input.element as HTMLInputElement).checked).toBe(true)
    expect(wrapper.find('[data-test="codex-panel"]').exists()).toBe(true)
  })

  it('uses custom routes while preserving the inactive owned-Codex choice', async () => {
    const id = 'a'.repeat(32)
    const endpoint = {
      id,
      name: 'Example',
      base_url: 'https://provider.example.test/v1',
      wire_api: 'chat' as const,
      models: { chat: 'example-chat' },
      efforts: {},
      token_configured: false,
    }
    vi.mocked(getApplicationSettings).mockResolvedValue({
      settings: allSettings.map((setting) =>
        setting.name === 'codex_home_owned' ? { ...setting, value: true } : setting,
      ),
    })
    vi.mocked(getModelSources).mockResolvedValue({
      active_source: id,
      endpoints: [endpoint],
    })
    vi.mocked(selectModelSource).mockResolvedValue({
      active_source: 'codex',
      endpoints: [endpoint],
    })
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'models')
    expect(
      (
        wrapper.get('[data-test="configuration-custom-api"]')
          .element as HTMLInputElement
      ).checked,
    ).toBe(true)
    expect(wrapper.find('[data-test="codex-panel"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="setting-input-chat_model"]').exists()).toBe(false)
    await wrapper.get('[data-test="configuration-custom-codex"]').setValue()
    await flushPromises()
    expect(wrapper.find('[data-test="codex-panel"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="setting-input-chat_model"]').exists()).toBe(true)
  })

  it('shows only capability controls on AI Capabilities', async () => {
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'ai')
    expect(wrapper.find('[data-test="query-financial-data-toggle"]').exists()).toBe(
      true,
    )
    expect(wrapper.find('[data-test="setting-input-web_search_live"]').exists()).toBe(
      true,
    )
    expect(wrapper.find('[data-test="setting-input-chat_model"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="configuration-custom-api"]').exists()).toBe(false)
  })

  it('opens an empty Custom API form and activates the first endpoint on creation', async () => {
    const id = 'b'.repeat(32)
    const endpoint = {
      id,
      name: 'Example',
      base_url: 'https://provider.example.test/v1',
      wire_api: 'chat' as const,
      models: {},
      efforts: {},
      token_configured: false,
    }
    vi.mocked(createModelEndpoint).mockResolvedValue({ id })
    vi.mocked(selectModelSource).mockResolvedValue({
      active_source: id,
      endpoints: [endpoint],
    })
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'models')
    await wrapper.get('[data-test="configuration-custom-api"]').setValue()
    expect(wrapper.find('[data-test="model-sources-panel"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="setting-input-chat_model"]').exists()).toBe(false)
    expect(selectModelSource).not.toHaveBeenCalled()
    await wrapper.get('[data-test="endpoint-name"]').setValue(endpoint.name)
    await wrapper.get('[data-test="endpoint-url"]').setValue(endpoint.base_url)
    await wrapper.get('[data-test="save-endpoint"]').trigger('click')
    await flushPromises()
    expect(selectModelSource).toHaveBeenCalledWith(id)
    expect(
      (
        wrapper.get('[data-test="configuration-custom-api"]')
          .element as HTMLInputElement
      ).checked,
    ).toBe(true)
  })

  it('shows no provider management controls to a ReadOnly viewer', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    useIdentityStore().role = 'ReadOnly'
    vi.mocked(getModelCatalog).mockResolvedValue({
      available: false,
      source_kind: 'custom',
      problem: 'synthetic unavailable',
      source: null,
      defaults: {},
      fallback_efforts: [],
      models: [],
    })
    const wrapper = mount(SettingsView, {
      global: {
        plugins: [pinia],
        stubs: { RouterLink: RouterLinkStub, teleport: true },
      },
    })
    await flushPromises()
    await openTab(wrapper, 'models')
    expect(wrapper.find('[data-test="model-sources-panel"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="setting-input-chat_model"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="codex-panel"]').exists()).toBe(false)
    expect(getModelSources).not.toHaveBeenCalled()
  })

  it('renders the enabled SQL default and persists its toggle', async () => {
    vi.mocked(updateAgentToolSettings).mockResolvedValue({
      ...defaultAgentTools,
      query_financial_data_enabled: true,
    })
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'ai')

    const sql = wrapper.find('[data-test="query-financial-data-toggle"]')
    expect((sql.element as HTMLInputElement).checked).toBe(true)

    await sql.setValue(false)
    await flushPromises()
    expect(updateAgentToolSettings).toHaveBeenCalledWith({
      query_financial_data_enabled: false,
    })
    expect((sql.element as HTMLInputElement).checked).toBe(true)
  })

  it('marks only the per-file settings as applying to the open file (#0425)', async () => {
    const wrapper = mountView()
    await flushPromises()
    expect(wrapper.find('[data-test="setting-scope-local_timezone"]').text()).toBe(
      'Applies only to the open database file.',
    )
    expect(wrapper.findAll('[data-test^="setting-scope-"]')).toHaveLength(1)
    await openTab(wrapper, 'ai')
    expect(wrapper.find('[data-test="query-financial-data-scope"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="setting-scope-chat_model"]').exists()).toBe(false)
  })

  it('offers Pyvisor only when it is configured', async () => {
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'ai')

    expect(wrapper.find('[data-test="sandbox-use-pyvisor"]').exists()).toBe(false)
    // There is no way to turn the sandbox off (#0419).
    expect(wrapper.find('[data-test="sandbox-backend"]').text()).not.toMatch(/\bOff\b/)
  })

  it('switches between the local sandbox and Pyvisor', async () => {
    const pyvisorReady = {
      ...defaultAgentTools,
      sandbox_backends: defaultAgentTools.sandbox_backends.map((b) =>
        b.backend === 'pyvisor'
          ? { ...b, available: true, unavailable_reason: null }
          : b,
      ),
    }
    vi.mocked(getAgentToolSettings).mockResolvedValue(pyvisorReady)
    vi.mocked(updateAgentToolSettings).mockResolvedValue({
      ...pyvisorReady,
      sandbox_backend: 'pyvisor',
      sandbox_backend_effective: 'pyvisor',
    })
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'ai')

    const toggle = wrapper.find('[data-test="sandbox-use-pyvisor"] input')
    expect(toggle.attributes('disabled')).toBeUndefined()
    await toggle.setValue(true)
    await flushPromises()
    expect(updateAgentToolSettings).toHaveBeenCalledWith({ sandbox_backend: 'pyvisor' })
    expect((toggle.element as HTMLInputElement).checked).toBe(true)
  })

  it('says when a stored Pyvisor is unavailable and chats use the local sandbox', async () => {
    vi.mocked(getAgentToolSettings).mockResolvedValue({
      ...defaultAgentTools,
      sandbox_backend: 'pyvisor',
      sandbox_backend_effective: 'pyodide',
    })
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'ai')
    expect(wrapper.find('[data-test="sandbox-backend-fallback"]').text()).toContain(
      'local sandbox',
    )
    // Checked, so it can still be switched back off.
    const toggle = wrapper.find('[data-test="sandbox-use-pyvisor"] input')
    expect(toggle.attributes('disabled')).toBeUndefined()
    expect(wrapper.find('[data-test="sandbox-pyvisor-unavailable"]').text()).toContain(
      'No Pyvisor server',
    )
  })

  it('reports a missing local sandbox host as a configuration error', async () => {
    vi.mocked(getAgentToolSettings).mockResolvedValue({
      ...defaultAgentTools,
      sandbox_backends: defaultAgentTools.sandbox_backends.map((b) =>
        b.backend === 'pyodide'
          ? { ...b, available: false, unavailable_reason: 'run `make sandbox-fetch`' }
          : b,
      ),
    })
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'ai')
    expect(wrapper.find('[data-test="sandbox-pyodide-unavailable"]').text()).toContain(
      'make sandbox-fetch',
    )
  })

  it('disables SQL when the restricted database account is unavailable', async () => {
    vi.mocked(getAgentToolSettings).mockResolvedValue({
      ...defaultAgentTools,
      query_financial_data_available: false,
      query_financial_data_unavailable_reason:
        'Separate read-only database access is unavailable; configure or restore the reporting connection.',
    })
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'ai')

    expect(
      wrapper.find('[data-test="query-financial-data-toggle"]').attributes('disabled'),
    ).toBeDefined()
    expect(
      wrapper.find('[data-test="query-financial-data-unavailable"]').text(),
    ).toContain('configure or restore')
  })

  it('restores the persisted toggle state when an update fails', async () => {
    vi.mocked(updateAgentToolSettings).mockRejectedValue(
      new Error('Reporting connection became unavailable'),
    )
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'ai')

    const sql = wrapper.find('[data-test="query-financial-data-toggle"]')
    await sql.setValue(false)
    await flushPromises()

    expect((sql.element as HTMLInputElement).checked).toBe(true)
    expect(wrapper.find('[data-test="settings-error"]').text()).toContain(
      'became unavailable',
    )
  })

  it('renders the settings page with the Import MS Money link', async () => {
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.find('h1').text()).toBe('Settings')
    await openTab(wrapper, 'imports')
    expect(wrapper.find('[data-test="settings-import-money"]').exists()).toBe(true)

    const link = wrapper.findComponent(RouterLinkStub)
    expect(link.exists()).toBe(true)
    expect(link.props('to')).toBe('/import-money')
    expect(link.text()).toContain('Import MS Money')
  })

  it('disables another Money import and shows its saved record', async () => {
    vi.mocked(getMoneyImportStatus).mockResolvedValue({
      imported: true,
      filename: 'books.mny',
      imported_at: '2026-11-24T12:00:00Z',
      summary: { created_count: 2, ledger_entries_inserted: 12, accounts: [] },
    })
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'imports')
    expect(wrapper.find('[data-test="settings-import-money"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="money-import-done"]').text()).toContain(
      'books.mny',
    )
    expect(wrapper.text()).toContain('To import again, start a new database.')
    expect(wrapper.find('[data-test="money-stored-summary"]').text()).toContain(
      '12 ledger entries',
    )
  })

  it('creates a label from the form and renders it in the list', async () => {
    const createdLabel = { id: 5, name: 'Groceries', color: '#2563eb', usage: 0 }
    vi.mocked(listLabels)
      .mockResolvedValueOnce([])
      .mockResolvedValue([createdLabel] as never)
    vi.mocked(createLabel).mockResolvedValue(createdLabel as never)

    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'labels')

    await wrapper.find('[data-test="new-label-name"]').setValue('Groceries')
    await wrapper.find('[data-test="add-label"]').trigger('click')
    await flushPromises()

    expect(createLabel).toHaveBeenCalledWith('Groceries', '#2563eb')
    expect(wrapper.find('[data-test="label-row"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('Groceries')
  })

  it('adjusts a label color via the hex input (triggers updateLabelColor)', async () => {
    const label = { id: 2, name: 'Web', color: '#2563eb', usage: 0 }
    vi.mocked(listLabels).mockResolvedValue([label] as never)
    vi.mocked(updateLabelColor).mockResolvedValue({
      ...label,
      color: '#059669',
    } as never)

    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'labels')

    await wrapper.find('[data-test="label-color-2"]').setValue('#059669')
    await flushPromises()

    expect(updateLabelColor).toHaveBeenCalledWith(2, '#059669')
  })

  it('disables delete for a used label with a hover tooltip and no dialog', async () => {
    const used = { id: 3, name: 'Used', color: '#2563eb', usage: 4 }
    vi.mocked(listLabels).mockResolvedValue([used] as never)

    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'labels')

    const btn = wrapper.find('[data-test="delete-label-3"]')
    expect(btn.attributes('disabled')).toBeDefined()
    expect(btn.attributes('title')).toContain('used by 4 entities')
    expect(wrapper.find('[data-test="label-usage-3"]').text()).toContain('4')

    await btn.trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="confirm-dialog"]').exists()).toBe(false)
    expect(deleteLabel).not.toHaveBeenCalled()
  })

  it('deletes an unused label after confirmation', async () => {
    const label = { id: 1, name: 'Gone', color: '#2563eb', usage: 0 }
    vi.mocked(listLabels).mockResolvedValue([label] as never)
    vi.mocked(deleteLabel).mockResolvedValue(undefined)

    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'labels')

    await wrapper.find('[data-test="delete-label-1"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="confirm-dialog"]').exists()).toBe(true)

    await wrapper.find('[data-test="confirm-ok"]').trigger('click')
    await flushPromises()
    expect(deleteLabel).toHaveBeenCalledWith(1)
  })

  it('shows an empty state when there are no labels', async () => {
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'labels')
    expect(wrapper.find('[data-test="labels-empty"]').exists()).toBe(true)
  })

  it('opens on the first tab and shows only that panel (#0196)', async () => {
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.findAll('[role="tab"]').map((tab) => tab.text())).toEqual([
      'General',
      'AI Models and API',
      'AI Capabilities',
      'Chat MCP',
      'Playbooks',
      'AI Advanced',
      'Imports',
      'Labels',
      'System',
    ])
    expect(
      wrapper.get('[data-test="settings-tab-general"]').attributes('aria-selected'),
    ).toBe('true')
    expect(wrapper.findAll('[role="tabpanel"]')).toHaveLength(1)
    expect(wrapper.find('[data-test="settings-panel-general"]').exists()).toBe(true)

    // The other tabs' controls appear when those tabs open.
    expect(wrapper.find('[data-test="add-label"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="settings-import-money"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="query-financial-data-toggle"]').exists()).toBe(
      false,
    )
    expect(wrapper.find('[data-test="settings-tab-memories"]').exists()).toBe(false)
  })

  it('keeps the MCP reveal across tabs and discards it when Admin access is lost', async () => {
    const empty = { available: true, configured: false, generation: null }
    const issued = {
      ...empty,
      configured: true,
      generation: 'current',
      token: 'synthetic-token',
    }
    vi.mocked(getMcpStatus).mockResolvedValueOnce(empty).mockResolvedValue(issued)
    vi.mocked(issueMcpToken).mockResolvedValue(issued)
    const wrapper = mountView()
    await flushPromises()
    const mcp = wrapper.get('[data-test="mcp-settings"]')
    await mcp.get('button').trigger('click')
    await flushPromises()
    expect(mcp.get<HTMLInputElement>('input[readonly]').element.value).toBe(
      issued.token,
    )

    await openTab(wrapper, 'labels')
    expect(mcp.isVisible()).toBe(false)
    await openTab(wrapper, 'general')
    expect(mcp.get<HTMLInputElement>('input[readonly]').element.value).toBe(
      issued.token,
    )

    useIdentityStore().role = 'ReadOnly'
    await flushPromises()
    expect(wrapper.find('[data-test="mcp-settings"]').exists()).toBe(false)
  })

  it('swaps the visible panel when another tab is selected', async () => {
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'labels')

    expect(wrapper.find('[data-test="settings-panel-labels"]').exists()).toBe(true)
    expect(wrapper.get('[data-test="settings-panel-general"]').isVisible()).toBe(false)
    expect(
      wrapper.get('[data-test="settings-tab-labels"]').attributes('aria-selected'),
    ).toBe('true')
    expect(
      wrapper.get('[data-test="settings-tab-general"]').attributes('aria-selected'),
    ).toBe('false')
    expect(wrapper.find('[data-test="query-financial-data-toggle"]').exists()).toBe(
      false,
    )
  })

  it('ties each panel to the tab that controls it', async () => {
    const wrapper = mountView()
    await flushPromises()

    for (const key of [
      'general',
      'models',
      'ai',
      'chat-mcp',
      'advanced',
      'imports',
      'labels',
      'system',
    ] as const) {
      await openTab(wrapper, key)
      const tab = wrapper.get(`[data-test="settings-tab-${key}"]`)
      const panel = wrapper.get(`[data-test="settings-panel-${key}"]`)
      expect(tab.attributes('aria-controls')).toBe(panel.attributes('id'))
      expect(panel.attributes('aria-labelledby')).toBe(tab.attributes('id'))
    }
  })

  it('moves between tabs with the arrow, Home and End keys', async () => {
    const wrapper = mountView()
    await flushPromises()
    const strip = wrapper.get('[data-test="settings-tabs"]')
    const selected = () =>
      strip
        .findAll('[role="tab"]')
        .find((tab) => tab.attributes('aria-selected') === 'true')
        ?.text()

    await wrapper.get('[data-test="settings-tab-general"]').trigger('keydown', {
      key: 'ArrowRight',
    })
    expect(selected()).toBe('AI Models and API')

    // Focus follows selection, so the next key acts on the newly selected tab.
    await wrapper.get('[data-test="settings-tab-models"]').trigger('keydown', {
      key: 'End',
    })
    expect(selected()).toBe('System')

    // The strip wraps rather than dead-ending.
    await wrapper.get('[data-test="settings-tab-system"]').trigger('keydown', {
      key: 'ArrowRight',
    })
    expect(selected()).toBe('General')

    await wrapper.get('[data-test="settings-tab-general"]').trigger('keydown', {
      key: 'ArrowLeft',
    })
    expect(selected()).toBe('System')

    await wrapper.get('[data-test="settings-tab-system"]').trigger('keydown', {
      key: 'Home',
    })
    expect(selected()).toBe('General')
  })

  it('keeps only the selected tab in the page tab order', async () => {
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'labels')

    expect(
      wrapper.get('[data-test="settings-tab-labels"]').attributes('tabindex'),
    ).toBe('0')
    expect(
      wrapper.get('[data-test="settings-tab-general"]').attributes('tabindex'),
    ).toBe('-1')
  })

  it('returns to the first tab on a fresh visit rather than persisting one', async () => {
    const first = mountView()
    await flushPromises()
    await openTab(first, 'labels')
    first.unmount()

    const second = mountView()
    await flushPromises()
    expect(second.find('[data-test="settings-panel-general"]').exists()).toBe(true)
  })

  // ---- the runtime-editable settings (#0198/#0199/#0200/#0201) -------------

  it('renders each stored setting with its current value and default', async () => {
    const wrapper = mountView()
    await flushPromises()

    const zone = wrapper.get('[data-test="setting-input-local_timezone"]')
      .element as HTMLSelectElement
    expect(zone.value).toBe('America/New_York')
    expect(
      wrapper.get('[data-test="setting-default-local_timezone"]').text(),
    ).toContain('America/New_York')

    await openTab(wrapper, 'advanced')
    expect(
      wrapper.get('[data-test="setting-default-chat_sse_heartbeat_seconds"]').text(),
    ).toContain('15 seconds')
  })

  it('places localhost controls last in General and saves token and port changes', async () => {
    const wrapper = mountView()
    await flushPromises()
    const panel = wrapper.get('[data-test="settings-panel-general"]')
    const inputs = panel.findAll('[data-test^="setting-input-"]')
    expect(inputs.slice(-2).map((input) => input.attributes('data-test'))).toEqual([
      'setting-input-desktop_port',
      'setting-input-desktop_token_required',
    ])
    const toggle = panel.get('[data-test="setting-input-desktop_token_required"]')
    expect((toggle.element as HTMLInputElement).checked).toBe(true)
    await toggle.setValue(false)
    await flushPromises()
    expect(updateApplicationSettings).toHaveBeenCalledWith({
      desktop_token_required: false,
    })
    const port = panel.get('[data-test="setting-input-desktop_port"]')
    await port.setValue('8123')
    await port.trigger('blur')
    await flushPromises()
    expect(updateApplicationSettings).toHaveBeenCalledWith({ desktop_port: '8123' })
  })

  it('disables desktop controls in a browser and explains why', async () => {
    vi.mocked(getApplicationSettings).mockResolvedValue({
      settings: allSettings.map((setting) =>
        setting.name.startsWith('desktop_')
          ? {
              ...setting,
              editable: false,
              disabled_reason: 'Available only in the Electron desktop app.',
            }
          : setting,
      ),
    })
    const wrapper = mountView()
    await flushPromises()
    for (const name of ['desktop_port', 'desktop_token_required']) {
      const input = wrapper.get(`[data-test="setting-input-${name}"]`)
      expect(input.attributes('disabled')).toBeDefined()
      expect(input.attributes('title')).toBe(
        'Available only in the Electron desktop app.',
      )
      expect(wrapper.get(`[data-test="setting-locked-${name}"]`).text()).toBe(
        'Available only in the Electron desktop app.',
      )
    }
    expect(
      wrapper.get('[data-test="setting-input-local_timezone"]').attributes('disabled'),
    ).toBeUndefined()
    expect(updateApplicationSettings).not.toHaveBeenCalled()
  })

  it('persists a changed setting and re-renders from the server response', async () => {
    vi.mocked(updateApplicationSettings).mockResolvedValue({
      settings: allSettings.map((setting) =>
        setting.name === 'chat_model'
          ? { ...setting, value: 'fast/Answering-Model' }
          : setting,
      ),
    })
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'models')

    const input = wrapper.get('[data-test="setting-input-chat_model"]')
    await input.setValue('fast/Answering-Model')
    await input.trigger('blur')
    await flushPromises()

    expect(updateApplicationSettings).toHaveBeenCalledWith({
      chat_model: 'fast/Answering-Model',
    })
    expect((input.element as HTMLInputElement).value).toBe('fast/Answering-Model')
  })

  it('clearing a route with a fall-back sends an empty value, not a name', async () => {
    vi.mocked(getApplicationSettings).mockResolvedValue({
      settings: [{ ...effortSetting, value: 'high' }],
    })
    vi.mocked(updateApplicationSettings).mockResolvedValue({
      settings: [effortSetting],
    })
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'models')

    const input = wrapper.get('[data-test="setting-input-chat_reasoning_effort"]')
    await input.setValue('')
    await input.trigger('blur')
    await flushPromises()

    expect(updateApplicationSettings).toHaveBeenCalledWith({
      chat_reasoning_effort: '',
    })
  })

  it('keeps a runtime setting draft through a live read and reconciles its own save', async () => {
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'advanced')
    const input = wrapper.get<HTMLInputElement>(
      '[data-test="setting-input-chat_sse_heartbeat_seconds"]',
    )
    await input.setValue('30')
    vi.mocked(getApplicationSettings).mockResolvedValue({
      settings: [{ ...heartbeatSetting, value: '20' }],
    })
    useDataSyncStore().runtime++
    useDataSyncStore().any++
    await flushPromises()
    expect(input.element.value).toBe('30')
    expect(updateApplicationSettings).not.toHaveBeenCalled()

    vi.mocked(updateApplicationSettings).mockResolvedValue({
      settings: [{ ...heartbeatSetting, value: '30.0' }],
    })
    await input.trigger('blur')
    await flushPromises()
    expect(updateApplicationSettings).toHaveBeenCalledWith({
      chat_sse_heartbeat_seconds: '30',
    })
    expect(input.element.value).toBe('30.0')
  })

  it('refuses to submit a value the server would reject', async () => {
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'advanced')

    const input = wrapper.get('[data-test="setting-input-chat_sse_heartbeat_seconds"]')
    await input.setValue('0')
    await input.trigger('blur')
    await flushPromises()

    expect(updateApplicationSettings).not.toHaveBeenCalled()
    expect(
      wrapper.get('[data-test="setting-error-chat_sse_heartbeat_seconds"]').text(),
    ).toContain('greater than 0')
  })

  it('restores the stored value when a save is refused', async () => {
    vi.mocked(updateApplicationSettings).mockRejectedValue(
      new Error('local_timezone must be a valid IANA timezone name'),
    )
    vi.mocked(getApplicationSettings).mockResolvedValue({ settings: allSettings })
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'models')

    const input = wrapper.get('[data-test="setting-input-chat_model"]')
    await input.setValue('rejected/Model')
    await input.trigger('blur')
    await flushPromises()

    expect(wrapper.get('[data-test="settings-error"]').text()).toContain(
      'valid IANA timezone',
    )
    expect((input.element as HTMLInputElement).value).toBe('gpt-5.1-codex')
  })

  // ---- the model and effort selects (#0330) --------------------------------

  const modelSetting = descriptor({
    kind: 'model',
    value: '',
    allow_empty: true,
    empty_means: 'Use the default model',
  })
  const effortSetting = descriptor({
    name: 'chat_reasoning_effort',
    label: 'Chat reasoning effort',
    kind: 'effort',
    value: '',
    allow_empty: true,
  })
  const listed = {
    available: true,
    problem: null,
    source: 'ChatGPT model list',
    defaults: { chat_model: 'gpt-a', chat_reasoning_effort: 'low' },
    fallback_efforts: ['low', 'medium', 'high'],
    models: [
      {
        id: 'gpt-a',
        display_name: 'GPT-A',
        description: null,
        efforts: ['low', 'high'],
        default_effort: 'low',
      },
      {
        id: 'gpt-b',
        display_name: 'GPT-B',
        description: null,
        efforts: [],
        default_effort: null,
      },
    ],
  }

  it('picks a model from what the provider serves', async () => {
    vi.mocked(getApplicationSettings).mockResolvedValue({
      settings: [modelSetting, effortSetting],
    })
    vi.mocked(getModelCatalog).mockResolvedValue(listed)
    vi.mocked(updateApplicationSettings).mockResolvedValue({
      settings: [{ ...modelSetting, value: 'gpt-b' }, effortSetting],
    })
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'models')

    const select = wrapper.get('[data-test="setting-input-chat_model"]')
    expect(select.element.tagName).toBe('SELECT')
    const options = select.findAll('option').map((o) => o.text())
    expect(options).toEqual(['Default (gpt-a)', 'GPT-A (gpt-a)', 'GPT-B (gpt-b)'])
    const efforts = wrapper
      .get('[data-test="setting-input-chat_reasoning_effort"]')
      .findAll('option')
      .map((o) => o.text())
    expect(efforts).toEqual(['Default (low)', 'low', 'high'])
    expect(wrapper.get('[data-test="model-list-source"]').text()).toContain(
      'ChatGPT model list',
    )

    await select.setValue('gpt-b')
    await flushPromises()
    expect(updateApplicationSettings).toHaveBeenCalledWith({ chat_model: 'gpt-b' })
  })

  it('keeps a stored model the provider does not offer', async () => {
    vi.mocked(getApplicationSettings).mockResolvedValue({
      settings: [{ ...modelSetting, value: 'gpt-old' }],
    })
    vi.mocked(getModelCatalog).mockResolvedValue(listed)
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'models')

    const select = wrapper.get('[data-test="setting-input-chat_model"]')
    expect((select.element as HTMLSelectElement).value).toBe('gpt-old')
    expect(select.text()).toContain('gpt-old — not offered by this provider')
    expect(updateApplicationSettings).not.toHaveBeenCalled()
  })

  it('falls back to free text, with the reason, when the list is unavailable', async () => {
    vi.mocked(getApplicationSettings).mockResolvedValue({ settings: [modelSetting] })
    vi.mocked(getModelCatalog).mockResolvedValue({
      ...listed,
      available: false,
      problem: 'the model list could not be fetched (HTTP 401)',
      models: [],
    })
    vi.mocked(updateApplicationSettings).mockResolvedValue({
      settings: [{ ...modelSetting, value: 'gpt-typed' }],
    })
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'models')

    const input = wrapper.get('[data-test="setting-input-chat_model"]')
    expect(input.element.tagName).toBe('INPUT')
    expect(
      wrapper.get('[data-test="setting-unavailable-chat_model"]').text(),
    ).toContain('HTTP 401')
    await input.setValue('gpt-typed')
    await input.trigger('blur')
    await flushPromises()
    expect(updateApplicationSettings).toHaveBeenCalledWith({ chat_model: 'gpt-typed' })
  })

  it('offers no provider-key panel: search comes with the Codex sign-in', async () => {
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'ai')
    expect(wrapper.find('[data-test="provider-keys"]').exists()).toBe(false)
  })

  it('explains where model sources and their credentials are configured', async () => {
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'advanced')
    expect(wrapper.get('[data-test="advanced-key-note"]').text()).toContain(
      'custom endpoint token',
    )
    expect(wrapper.get('[data-test="advanced-key-note"]').text()).toContain(
      'Codex profile',
    )
    expect(wrapper.get('[data-test="advanced-key-note"]').text()).toContain(
      'AI Models and API',
    )
  })

  // ---- the read-only System tab (#0202) -----------------------------------

  it('reads the live configuration on each visit rather than at mount', async () => {
    const wrapper = mountView()
    await flushPromises()
    expect(getSystemConfiguration).not.toHaveBeenCalled()

    await openTab(wrapper, 'system')
    expect(getSystemConfiguration).toHaveBeenCalledTimes(1)
    await openTab(wrapper, 'labels')
    await openTab(wrapper, 'system')
    expect(getSystemConfiguration).toHaveBeenCalledTimes(2)
  })

  it('shows each setting with its source, and no control that writes', async () => {
    vi.mocked(getSystemConfiguration).mockResolvedValue({
      settings: [
        {
          name: 'database_url',
          label: 'Application database',
          group: 'Connections',
          value: 'postgresql+asyncpg://app:***@db.example:5432/midinero',
          source: 'environment',
          editable: false,
          env_var: 'MIDINERO_DATABASE_URL',
          note: 'A database connection cannot be configured from the database.',
          ignored_env_value: null,
        },
        {
          name: 'codex_credential',
          label: 'Codex credential',
          group: 'AI provider',
          value: 'ChatGPT sign-in',
          source: 'codex profile',
          editable: false,
          env_var: 'CODEX_HOME',
          note: 'A secret. Only its mode is shown, under any role.',
          ignored_env_value: null,
        },
      ],
      derived: [
        {
          name: 'compute_sandbox',
          label: 'Compute sandbox',
          value: 'Local Python (Pyodide), deno host',
          detail: 'Python on this machine, in the Deno host: no shell, no network.',
        },
      ],
    })
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'system')

    const panel = wrapper.get('[data-test="settings-panel-system"]')
    expect(wrapper.get('[data-test="system-value-database_url"]').text()).toContain(
      'app:***@db.example:5432',
    )
    expect(wrapper.get('[data-test="system-source-database_url"]').text()).toContain(
      'environment',
    )
    expect(wrapper.get('[data-test="system-value-codex_credential"]').text()).toBe(
      'ChatGPT sign-in',
    )
    expect(
      wrapper.get('[data-test="system-derived-compute_sandbox"]').text(),
    ).toContain('Local Python (Pyodide)')
    // Read-only for every role: the panel renders nothing that writes.
    expect(panel.findAll('input, select, textarea, button')).toHaveLength(0)
  })

  it('shows a retired variable that is still set as ignored', async () => {
    vi.mocked(getSystemConfiguration).mockResolvedValue({
      settings: [
        {
          name: 'chat_model',
          label: 'Chat model',
          group: 'Application settings',
          value: 'gpt-5.1-codex',
          source: 'stored',
          editable: true,
          env_var: 'MIDINERO_CHAT_MODEL',
          note: 'MIDINERO_CHAT_MODEL is still set and is ignored.',
          ignored_env_value: 'stale/Model',
        },
      ],
      derived: [],
    })
    const wrapper = mountView()
    await flushPromises()
    await openTab(wrapper, 'system')

    const ignored = wrapper.get('[data-test="system-ignored-chat_model"]').text()
    expect(ignored).toContain('MIDINERO_CHAT_MODEL=stale/Model')
    expect(ignored).toContain('ignored')
  })
})
