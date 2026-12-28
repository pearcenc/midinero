<script setup lang="ts">
import { Plus, Settings, Trash2, Upload } from '@lucide/vue'
import { computed, nextTick, onMounted, ref, watch } from 'vue'

import { getMoneyImportStatus } from '@/api/importMoney'
import MoneyImportNotice from '@/components/MoneyImportNotice.vue'
import type { MoneyImportStatus } from '@/api/types'
import type { LabelWithUsage } from '@/api/types'
import type {
  AgentToolSettings,
  SandboxBackend,
  ModelCatalog,
  ModelSources,
  SettingDescriptor,
  SettingValue,
  SystemConfiguration,
} from '@/api/types'
import {
  getAgentToolSettings,
  getApplicationSettings,
  getModelCatalog,
  getModelSources,
  getSystemConfiguration,
  updateAgentToolSettings,
  updateApplicationSettings,
  selectModelSource,
} from '@/api/settings'
import { useServerRefresh } from '@/stores/dataSync'
import { request } from '@/api/client'
import TitleBarActions from '@/components/TitleBarActions.vue'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import SettingField from '@/components/SettingField.vue'
import CodexSignInPanel from '@/components/CodexSignInPanel.vue'
import ChatMcpSettingsPanel from '@/components/ChatMcpSettingsPanel.vue'
import PlaybookSettingsPanel from '@/components/PlaybookSettingsPanel.vue'
import McpSettingsPanel from '@/components/McpSettingsPanel.vue'
import ModelSourcesPanel from '@/components/ModelSourcesPanel.vue'
import { settingChoices } from '@/utils/modelChoices'
import LabelPill from '@/components/LabelPill.vue'
import { READ_ONLY_TITLE } from '@/utils/readOnly'
import { useIdentityStore } from '@/stores/identity'
import { useLabelsStore } from '@/stores/labels'

const moneyImportStatus = ref<MoneyImportStatus | null>(null)
const store = useLabelsStore()
// Agent-tool settings and the stored application settings are operational state
// and stay editable for everyone. Labels are financial records, and the MS Money
// import writes them wholesale, so both are gated on `canWrite` (#0188).
// The server locks the timezone and credential-home setting for ReadOnly.
const identity = useIdentityStore()

/**
 * Settings is grouped into tabs rather than one growing column (#0196). The
 * Labels list has no upper bound, so a stacked layout can push an unrelated
 * setting off screen entirely; a tab strip keeps every group one click away
 * however long any one of them gets.
 *
 * General, AI Models and API, AI Capabilities, and AI Advanced hold the
 * runtime settings. System answers "how is this deployment configured"
 * without a shell. Advanced is separated on purpose — a bad timeout produces a
 * turn that hangs with nothing pointing back at the setting that caused it,
 * unlike a bad model name, which fails loudly on the next call.
 *
 * `writeOnly` marks a group whose whole panel is gated on `canWrite` (#0188).
 * Such a tab is absent for a read-only viewer rather than present and empty —
 * an empty panel reads as a broken page, a missing tab reads as intentional.
 */
const SETTINGS_TABS = [
  { key: 'general', label: 'General' },
  { key: 'models', label: 'AI Models and API' },
  { key: 'ai', label: 'AI Capabilities' },
  { key: 'chat-mcp', label: 'Chat MCP', writeOnly: true },
  { key: 'playbooks', label: 'Playbooks' },
  { key: 'advanced', label: 'AI Advanced' },
  { key: 'imports', label: 'Imports', writeOnly: true },
  { key: 'labels', label: 'Labels' },
  { key: 'system', label: 'System' },
] as const

type SettingsTabKey = (typeof SETTINGS_TABS)[number]['key']

const tabs = computed(() =>
  SETTINGS_TABS.filter((tab) => !('writeOnly' in tab) || identity.canWrite),
)
const activeTab = ref<SettingsTabKey>(SETTINGS_TABS[0].key)
const tabButtons = ref<(HTMLButtonElement | null)[]>([])

// The tab set is derived from the role, which can resolve after mount. Falling
// back keeps a viewer who loses a tab on a rendered page instead of a blank one.
watch(tabs, (available) => {
  if (!available.some((tab) => tab.key === activeTab.value)) {
    activeTab.value = available[0].key
  }
})

function setTabButton(el: Element | null, index: number): void {
  tabButtons.value[index] = el as HTMLButtonElement | null
}

/** Arrow/Home/End move between tabs, which is what `role="tablist"` promises. */
function onTabKeydown(event: KeyboardEvent, index: number): void {
  const count = tabs.value.length
  const moves: Record<string, number> = {
    ArrowRight: (index + 1) % count,
    ArrowLeft: (index - 1 + count) % count,
    Home: 0,
    End: count - 1,
  }
  const target = moves[event.key]
  if (target === undefined) return
  event.preventDefault()
  activeTab.value = tabs.value[target].key
  void nextTick(() => tabButtons.value[target]?.focus())
}

const newName = ref('')
const newColor = ref('#2563eb')
const error = ref<string | null>(null)
// Delete is blocked by ordinary label usage; Budget references clear on delete.
const deleteTarget = ref<LabelWithUsage | null>(null)
const agentTools = ref<AgentToolSettings | null>(null)
const savingAgentTool = ref<string | null>(null)

// ---- the runtime-editable settings (#0198/#0199/#0200/#0201) ---------------

const appSettings = ref<SettingDescriptor[]>([])
const savingSetting = ref<string | null>(null)

/**
 * Every load replaces the descriptors with fresh objects, so each control
 * re-syncs from the server's answer even when the value is unchanged — which is
 * exactly the case after a *refused* save, where the rejected edit must not be
 * left sitting in the box as if it had stuck.
 */
function adoptSettings(loaded: SettingDescriptor[]): void {
  appSettings.value = loaded.map((setting) => ({ ...setting }))
}

const settingsIn = (group: string) =>
  computed(() => appSettings.value.filter((setting) => setting.group === group))
const generalSettings = settingsIn('general')
const activeModelSource = ref('codex')
const modelSources = ref<ModelSources | null>(null)
const customApiDraftSelected = ref(false)
const savingConfiguration = ref(false)
const editingProvider = ref(false)
const modelSourceRefreshBlocked = () =>
  savingConfiguration.value || (activeTab.value === 'models' && editingProvider.value)
const customModelSourceSelected = computed(() => activeModelSource.value !== 'codex')
const selectedConfiguration = computed(() =>
  customModelSourceSelected.value || customApiDraftSelected.value
    ? 'custom-api'
    : ownedCodexSelected.value
      ? 'custom-codex'
      : 'user-codex',
)
const codexRouteNames = new Set(['chat_model', 'chat_reasoning_effort'])
const modelSettings = computed(() =>
  appSettings.value.filter(
    (setting) =>
      setting.group === 'ai' &&
      setting.name !== 'codex_home_owned' &&
      codexRouteNames.has(setting.name) &&
      !customModelSourceSelected.value,
  ),
)
const capabilitySettings = computed(() =>
  appSettings.value.filter(
    (setting) =>
      setting.group === 'ai' &&
      setting.name !== 'codex_home_owned' &&
      !codexRouteNames.has(setting.name),
  ),
)
const ownedCodexSelected = computed(
  () =>
    appSettings.value.find((setting) => setting.name === 'codex_home_owned')?.value ===
    true,
)
const advancedSettings = settingsIn('advanced')

// ---- the model and effort selects (#0330) ----------------------------------

/**
 * Loaded beside, not before, the rest of the page: the provider may be slow or
 * unreachable, and until it answers the model fields stay free text.
 */
const modelCatalog = ref<ModelCatalog | null>(null)

let catalogRead = 0
let catalogRequest: Promise<ModelCatalog> | undefined
async function loadModelCatalog(fresh = false): Promise<void | false> {
  if (fresh) catalogRequest = undefined
  const request = ++catalogRead
  const pending = (catalogRequest ??= getModelCatalog())
  try {
    const catalog = await pending
    if (request !== catalogRead) return
    modelCatalog.value = catalog
    if (!identity.canWrite && modelCatalog.value.source_kind === 'custom') {
      activeModelSource.value = 'custom'
    }
  } catch (err) {
    if (request !== catalogRead) return
    modelCatalog.value = {
      available: false,
      problem: err instanceof Error ? err.message : String(err),
      source: null,
      defaults: {},
      fallback_efforts: [],
      models: [],
    }
    return false
  } finally {
    if (catalogRequest === pending) catalogRequest = undefined
  }
}

async function modelSourceChanged(source: string): Promise<void> {
  activeModelSource.value = source
  customApiDraftSelected.value = false
  await loadModelCatalog(true)
}

let sourcesRead = 0
let stagedSources: { request: number; sources: ModelSources } | undefined
watch(modelSourceRefreshBlocked, (blocked) => {
  if (blocked || !stagedSources) return
  const { request, sources } = stagedSources
  stagedSources = undefined
  if (request === sourcesRead) void adoptModelSources(sources, true)
})

async function adoptModelSources(
  sources: ModelSources,
  passive: boolean,
): Promise<void | false> {
  modelSources.value = sources
  activeModelSource.value = sources.active_source
  if (!passive) customApiDraftSelected.value = false
  return loadModelCatalog(passive)
}

async function loadModelSources(passive = false): Promise<void | false> {
  if (!identity.canWrite) return loadModelCatalog()
  const request = ++sourcesRead
  const sources = await getModelSources()
  if (request !== sourcesRead) return
  if (passive && modelSourceRefreshBlocked()) {
    stagedSources = { request, sources }
    return
  }
  return adoptModelSources(sources, passive)
}

async function selectConfiguration(mode: string): Promise<void> {
  if (mode === selectedConfiguration.value || savingConfiguration.value) return
  sourcesRead++
  catalogRead++
  settingsRead++
  savingConfiguration.value = true
  error.value = null
  try {
    if (mode === 'custom-api') {
      const source =
        modelSources.value?.active_source !== 'codex'
          ? modelSources.value?.active_source
          : modelSources.value?.endpoints[0]?.id
      if (source) {
        modelSources.value = await selectModelSource(source)
        await modelSourceChanged(source)
      } else {
        customApiDraftSelected.value = true
      }
    } else {
      if (activeModelSource.value !== 'codex') {
        modelSources.value = await selectModelSource('codex')
        activeModelSource.value = 'codex'
      }
      customApiDraftSelected.value = false
      const owned = mode === 'custom-codex'
      if (ownedCodexSelected.value !== owned) {
        adoptSettings(
          (await updateApplicationSettings({ codex_home_owned: owned })).settings,
        )
      }
      await loadModelCatalog()
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
    try {
      await Promise.all([
        loadModelSources(),
        getApplicationSettings().then((result) => adoptSettings(result.settings)),
      ])
    } catch {
      // Keep the original save error visible.
    }
  } finally {
    savingConfiguration.value = false
  }
}

async function sourcesChanged(sources: ModelSources): Promise<void> {
  sourcesRead++
  modelSources.value = sources
  await modelSourceChanged(sources.active_source)
}

const choicesFor = (setting: SettingDescriptor) =>
  settingChoices(setting, appSettings.value, modelCatalog.value)

// ---- the read-only System tab (#0202) --------------------------------------

const systemConfig = ref<SystemConfiguration | null>(null)
const systemLoading = ref(false)
const backups = ref<{ available: boolean; latest: string | null } | null>(null)

let backupRead = 0
async function loadBackups(): Promise<void> {
  const requestId = ++backupRead
  const result = await request<typeof backups.value>('/api/backups')
  if (requestId === backupRead) backups.value = result
}
useServerRefresh(() => {
  if (activeTab.value === 'system') return loadBackups()
}, 'runtime')
/** Groups, in the order the server listed them, so the tab reads top-down. */
const systemGroups = computed(() => {
  const groups = new Map<string, SystemConfiguration['settings']>()
  for (const report of systemConfig.value?.settings ?? []) {
    const rows = groups.get(report.group) ?? []
    rows.push(report)
    groups.set(report.group, rows)
  }
  return [...groups.entries()].map(([name, rows]) => ({ name, rows }))
})

let settingsRead = 0
const settingsLoading = ref(false)
const settingsBusy = () =>
  Boolean(savingSetting.value || savingAgentTool.value || modelSourceRefreshBlocked())
async function loadSettings(): Promise<void | false> {
  const request = ++settingsRead
  settingsLoading.value = true
  try {
    const [loadedAgentTools, loadedSettings, loadedMoneyStatus] = await Promise.all([
      getAgentToolSettings(),
      getApplicationSettings(),
      getMoneyImportStatus(),
    ])
    if (request !== settingsRead) return
    moneyImportStatus.value = loadedMoneyStatus
    agentTools.value = loadedAgentTools
    adoptSettings(loadedSettings.settings)
  } catch (err) {
    if (request === settingsRead)
      error.value = err instanceof Error ? err.message : String(err)
    return false
  } finally {
    settingsLoading.value = false
  }
}

onMounted(() => {
  void store.load().catch((err) => {
    error.value = String(err)
  })
  void loadSettings()
  void loadModelSources().catch((err) => {
    error.value = err instanceof Error ? err.message : String(err)
    void loadModelCatalog()
  })
})

useServerRefresh(loadSettings, 'any', () => settingsLoading.value || settingsBusy())
useServerRefresh(() => loadModelSources(true), 'runtime', modelSourceRefreshBlocked)
useServerRefresh(
  async () => {
    if (activeTab.value === 'models') return loadModelCatalog()
    if (activeTab.value === 'system') return loadSystem()
  },
  'connection',
  () => savingConfiguration.value || systemLoading.value,
)
useServerRefresh(
  () => {
    if (activeTab.value === 'system') return loadSystem()
  },
  'any',
  () => systemLoading.value,
)

/**
 * The System tab reads on open rather than at mount so it can
 * reflect the *live* configuration on each visit rather than a value captured
 * once at load (#0202).
 */
watch(activeTab, (tab) => {
  if (tab === 'system') {
    void loadSystem()
    void loadBackups().catch(() => undefined)
  }
})

async function loadSystem(): Promise<void | false> {
  systemLoading.value = true
  error.value = null
  try {
    systemConfig.value = await getSystemConfiguration()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
    return false
  } finally {
    systemLoading.value = false
  }
}

async function saveSetting(name: string, value: SettingValue): Promise<void> {
  settingsRead++
  savingSetting.value = name
  error.value = null
  try {
    // The response is the whole settings list, so the page re-renders from what
    // the server stored rather than from what the control believes it sent.
    const result = await updateApplicationSettings({ [name]: value })
    adoptSettings(result.settings)
    if (name === 'codex_home_owned') await loadModelCatalog()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
    // A rejected write changed nothing on the server, so put the control back.
    try {
      adoptSettings((await getApplicationSettings()).settings)
    } catch {
      // Keep the reported save error; a failed re-read adds nothing useful.
    }
  } finally {
    savingSetting.value = null
  }
}

async function setAgentTool(key: 'query_financial_data_enabled', enabled: boolean) {
  if (!agentTools.value) return
  settingsRead++
  const previous = { ...agentTools.value }
  agentTools.value = { ...agentTools.value, [key]: enabled }
  savingAgentTool.value = key
  error.value = null
  try {
    agentTools.value = await updateAgentToolSettings({ [key]: enabled })
  } catch (err) {
    agentTools.value = previous
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    savingAgentTool.value = null
  }
}

// The sandbox is always on (#0419): Pyodide unless Pyvisor is chosen.
const pyvisorStatus = computed(() =>
  (agentTools.value?.sandbox_backends ?? []).find((b) => b.backend === 'pyvisor'),
)
const pyodideStatus = computed(() =>
  (agentTools.value?.sandbox_backends ?? []).find((b) => b.backend === 'pyodide'),
)

async function setSandboxBackend(backend: SandboxBackend) {
  if (!agentTools.value || agentTools.value.sandbox_backend === backend) return
  settingsRead++
  const previous = { ...agentTools.value }
  agentTools.value = { ...agentTools.value, sandbox_backend: backend }
  savingAgentTool.value = 'sandbox_backend'
  error.value = null
  try {
    agentTools.value = await updateAgentToolSettings({ sandbox_backend: backend })
  } catch (err) {
    agentTools.value = previous
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    savingAgentTool.value = null
  }
}

async function addLabel() {
  if (!identity.canWrite) return
  const name = newName.value.trim()
  if (!name) return
  try {
    await store.ensure(name, newColor.value)
    newName.value = ''
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}

async function changeColor(label: LabelWithUsage, color: string) {
  if (!identity.canWrite) return
  try {
    await store.updateColor(label.id, color)
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}

function requestDelete(label: LabelWithUsage) {
  if (!identity.canWrite) return
  // A used label's button is disabled with a hover tooltip; no dialog either way.
  if (label.usage > 0) return
  deleteTarget.value = label
}

async function confirmDelete() {
  if (!identity.canWrite) return
  const target = deleteTarget.value
  if (!target) return
  deleteTarget.value = null
  try {
    await store.remove(target.id)
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}
</script>

<template>
  <section class="settings-view">
    <header class="mn-title-bar">
      <h1 class="mn-page-title">
        <Settings :size="18" aria-hidden="true" />
        Settings
      </h1>
      <TitleBarActions />
    </header>

    <div class="settings-body mn-page-body">
      <p v-if="error" class="error" data-test="settings-error">{{ error }}</p>

      <div
        class="tabs"
        role="tablist"
        aria-label="Settings sections"
        data-test="settings-tabs"
      >
        <button
          v-for="(tab, index) in tabs"
          :id="`settings-tab-${tab.key}`"
          :key="tab.key"
          :ref="(el) => setTabButton(el as Element | null, index)"
          type="button"
          class="tab"
          :class="{ active: activeTab === tab.key }"
          role="tab"
          :aria-selected="activeTab === tab.key"
          :aria-controls="`settings-panel-${tab.key}`"
          :tabindex="activeTab === tab.key ? 0 : -1"
          :data-test="`settings-tab-${tab.key}`"
          @click="activeTab = tab.key"
          @keydown="onTabKeydown($event, index)"
        >
          {{ tab.label }}
        </button>
      </div>

      <section
        v-show="activeTab === 'general'"
        id="settings-panel-general"
        class="mn-card"
        role="tabpanel"
        aria-labelledby="settings-tab-general"
        tabindex="0"
        data-test="settings-panel-general"
      >
        <h2 class="mn-section-title">General</h2>
        <p class="muted">The app's date basis and desktop localhost access.</p>
        <div class="setting-list">
          <SettingField
            v-for="setting in generalSettings"
            :key="setting.name"
            :setting="setting"
            :saving="savingSetting === setting.name"
            @save="saveSetting"
          />
        </div>
        <McpSettingsPanel v-if="identity.canWrite" />
      </section>

      <section
        v-if="activeTab === 'ai'"
        id="settings-panel-ai"
        class="mn-card"
        role="tabpanel"
        aria-labelledby="settings-tab-ai"
        tabindex="0"
        data-test="settings-panel-ai"
      >
        <h2 class="mn-section-title">AI Capabilities</h2>
        <p class="muted">Control model-backed financial-analysis capabilities.</p>

        <div v-if="agentTools" class="agent-tool-list">
          <label class="agent-tool-row">
            <input
              type="checkbox"
              :checked="agentTools.query_financial_data_enabled"
              :disabled="
                !agentTools.query_financial_data_available ||
                savingAgentTool === 'query_financial_data_enabled'
              "
              data-test="query-financial-data-toggle"
              @change="
                setAgentTool(
                  'query_financial_data_enabled',
                  ($event.target as HTMLInputElement).checked,
                )
              "
            />
            <span>
              <strong>SQL financial queries</strong>
              <small>
                Let the agent run one bounded SQL statement through the separate
                read-only database account. Enabled by default.
              </small>
              <small data-test="query-financial-data-scope">
                Applies only to the open database file.
              </small>
              <small
                v-if="!agentTools.query_financial_data_available"
                class="tool-unavailable"
                data-test="query-financial-data-unavailable"
              >
                {{ agentTools.query_financial_data_unavailable_reason }}
              </small>
            </span>
          </label>

          <div class="sandbox-choice" data-test="sandbox-backend">
            <!-- Hidden unless Pyvisor is configured, or stored, so it can be turned off. -->
            <label
              v-if="
                pyvisorStatus?.available || agentTools.sandbox_backend === 'pyvisor'
              "
              class="agent-tool-row"
              data-test="sandbox-use-pyvisor"
            >
              <input
                type="checkbox"
                :checked="agentTools.sandbox_backend === 'pyvisor'"
                :disabled="savingAgentTool === 'sandbox_backend'"
                @change="
                  setSandboxBackend(
                    ($event.target as HTMLInputElement).checked ? 'pyvisor' : 'pyodide',
                  )
                "
              />
              <span>
                <strong>Use Pyvisor instead of the local sandbox</strong>
                <small>
                  The agent runs code over large row sets and uploaded files in a
                  sandbox. By default that is Python on this computer, with no shell and
                  no network. Pyvisor is a remote, network-less sandbox with a shell;
                  rows are sent to that server.
                </small>
                <small
                  v-if="!pyvisorStatus?.available"
                  class="tool-unavailable"
                  data-test="sandbox-pyvisor-unavailable"
                >
                  {{ pyvisorStatus?.unavailable_reason }}
                </small>
              </span>
            </label>
            <small
              v-if="agentTools.sandbox_backend !== agentTools.sandbox_backend_effective"
              class="tool-unavailable"
              data-test="sandbox-backend-fallback"
            >
              Pyvisor is selected but unavailable, so chats use the local sandbox.
            </small>
            <small
              v-if="
                agentTools.sandbox_backend_effective === 'pyodide' &&
                pyodideStatus &&
                !pyodideStatus.available
              "
              class="tool-unavailable"
              data-test="sandbox-pyodide-unavailable"
            >
              The local sandbox is not installed: {{ pyodideStatus.unavailable_reason }}
            </small>
          </div>
        </div>

        <div class="setting-list">
          <SettingField
            v-for="setting in capabilitySettings"
            :key="setting.name"
            :setting="setting"
            :saving="savingSetting === setting.name"
            @save="saveSetting"
          />
        </div>
      </section>

      <section
        v-if="activeTab === 'playbooks'"
        id="settings-panel-playbooks"
        class="mn-card"
        role="tabpanel"
        aria-labelledby="settings-tab-playbooks"
        tabindex="0"
      >
        <PlaybookSettingsPanel />
      </section>

      <section
        v-if="activeTab === 'chat-mcp'"
        id="settings-panel-chat-mcp"
        class="mn-card"
        role="tabpanel"
        aria-labelledby="settings-tab-chat-mcp"
        data-test="settings-panel-chat-mcp"
        tabindex="0"
      >
        <ChatMcpSettingsPanel />
      </section>

      <section
        v-if="activeTab === 'models'"
        id="settings-panel-models"
        class="mn-card"
        role="tabpanel"
        aria-labelledby="settings-tab-models"
        tabindex="0"
        data-test="settings-panel-models"
      >
        <h2 class="mn-section-title">AI Models and API</h2>
        <fieldset
          class="configuration-options"
          :disabled="!identity.canWrite || savingConfiguration"
        >
          <legend>Model configuration</legend>
          <label>
            <input
              type="radio"
              name="model-configuration"
              value="user-codex"
              :checked="selectedConfiguration === 'user-codex'"
              data-test="configuration-user-codex"
              @change="selectConfiguration('user-codex')"
            />
            User Codex Profile
          </label>
          <label>
            <input
              type="radio"
              name="model-configuration"
              value="custom-codex"
              :checked="selectedConfiguration === 'custom-codex'"
              data-test="configuration-custom-codex"
              @change="selectConfiguration('custom-codex')"
            />
            Custom Codex Profile
          </label>
          <label>
            <input
              type="radio"
              name="model-configuration"
              value="custom-api"
              :checked="selectedConfiguration === 'custom-api'"
              data-test="configuration-custom-api"
              @change="selectConfiguration('custom-api')"
            />
            Custom API
          </label>
        </fieldset>

        <template v-if="selectedConfiguration === 'custom-api'">
          <ModelSourcesPanel
            v-if="identity.canWrite && modelSources"
            :catalog="modelCatalog"
            :sources="modelSources"
            @sources-changed="sourcesChanged"
            @editing-changed="editingProvider = $event"
          />
          <p v-else-if="!modelSources" class="muted">Loading model sources…</p>
        </template>
        <template v-else>
          <CodexSignInPanel
            v-if="identity.canWrite && selectedConfiguration === 'custom-codex'"
            @signed-in="loadModelCatalog"
          />
          <p class="muted">
            {{
              selectedConfiguration === 'custom-codex'
                ? 'This midinero-owned Codex profile is separate from your existing Codex login.'
                : 'The app uses your existing Codex profile.'
            }}
          </p>
          <p class="muted">
            Choose the model and reasoning effort the chat agent uses. Changes apply to
            the next model call.
          </p>
          <p
            v-if="modelCatalog?.available && modelCatalog.source"
            class="muted"
            data-test="model-list-source"
          >
            Model list: {{ modelCatalog.source }}.
          </p>
          <div class="setting-list">
            <SettingField
              v-for="setting in modelSettings"
              :key="setting.name"
              :setting="setting"
              :saving="savingSetting === setting.name"
              :choices="choicesFor(setting)"
              @save="saveSetting"
            />
          </div>
        </template>
      </section>

      <section
        v-if="activeTab === 'advanced'"
        id="settings-panel-advanced"
        class="mn-card"
        role="tabpanel"
        aria-labelledby="settings-tab-advanced"
        tabindex="0"
        data-test="settings-panel-advanced"
      >
        <h2 class="mn-section-title">AI Advanced</h2>
        <p class="muted">
          The budgets that bound a chat turn. Worth changing when a model is slow or a
          turn is dying in a way the logs do not explain — and worth leaving alone
          otherwise: an impossibly short budget produces a turn that fails with nothing
          pointing back at the setting that caused it. A change applies to the next turn
          started; a turn already running keeps the budgets it began with.
        </p>
        <p class="muted" data-test="advanced-key-note">
          The active model source and its model routes are configured on the
          <strong>AI Models and API</strong> tab. A custom endpoint token can be
          replaced or removed there, but its value is never displayed again. The
          external Codex profile is configured with Codex itself.
        </p>
        <div class="setting-list">
          <SettingField
            v-for="setting in advancedSettings"
            :key="setting.name"
            :setting="setting"
            :saving="savingSetting === setting.name"
            @save="saveSetting"
          />
        </div>
      </section>

      <section
        v-if="activeTab === 'imports' && identity.canWrite"
        id="settings-panel-imports"
        class="mn-card"
        role="tabpanel"
        aria-labelledby="settings-tab-imports"
        tabindex="0"
        data-test="settings-panel-imports"
      >
        <h2 class="mn-section-title">Imports</h2>
        <MoneyImportNotice
          v-if="moneyImportStatus?.imported"
          :status="moneyImportStatus"
        />
        <p v-else-if="!moneyImportStatus">Checking Money import status…</p>
        <RouterLink
          v-else
          to="/import-money"
          class="settings-link"
          data-test="settings-import-money"
        >
          <Upload :size="16" aria-hidden="true" />
          <span>
            <strong>Import MS Money</strong>
            <small
              >Moves your accounts, transactions, and scheduled bills and deposits from
              a Money (.mny) file into this database. You can import once: after that,
              this app is your record and Money import is turned off for this
              database.</small
            >
          </span>
        </RouterLink>
      </section>

      <section
        v-if="activeTab === 'labels'"
        id="settings-panel-labels"
        class="mn-card"
        role="tabpanel"
        aria-labelledby="settings-tab-labels"
        tabindex="0"
        data-test="settings-panel-labels"
      >
        <h2 class="mn-section-title">Labels</h2>
        <p class="muted">
          Labels render as small colored pills in the ledger and Bills list. Each label
          keeps its own outline color. Budget groups ledger entries and recurring plans
          by that same label; each record has at most one assignment.
        </p>

        <div v-if="identity.canWrite" class="label-create">
          <input
            v-model="newName"
            class="mn-input label-name-input"
            placeholder="Label name"
            data-test="new-label-name"
            @keyup.enter="addLabel"
          />
          <input
            v-model="newColor"
            type="color"
            class="label-color-input"
            data-test="new-label-color"
          />
          <button
            type="button"
            class="mn-btn mn-btn--accent"
            data-test="add-label"
            @click="addLabel"
          >
            <Plus :size="14" aria-hidden="true" /> Add label
          </button>
        </div>

        <ul v-if="store.labels.length > 0" class="label-list" data-test="label-list">
          <li
            v-for="label in store.labels"
            :key="label.id"
            class="label-row"
            data-test="label-row"
          >
            <LabelPill :name="label.name" :color="label.color" class="label-preview" />
            <span class="label-name">{{ label.name }}</span>
            <input
              type="color"
              class="label-color-input"
              :value="label.color"
              :disabled="!identity.canWrite"
              :title="identity.canWrite ? undefined : READ_ONLY_TITLE"
              :data-test="`label-color-${label.id}`"
              @change="changeColor(label, ($event.target as HTMLInputElement).value)"
            />
            <span class="usage" :data-test="`label-usage-${label.id}`">
              used by {{ label.usage }} entit{{ label.usage === 1 ? 'y' : 'ies' }}
            </span>
            <button
              v-if="identity.canWrite"
              type="button"
              class="mn-btn mn-btn--sm mn-btn--ghost-danger"
              :disabled="label.usage > 0"
              :title="label.usage > 0 ? `used by ${label.usage} entities` : undefined"
              :data-test="`delete-label-${label.id}`"
              @click="requestDelete(label)"
            >
              <Trash2 :size="13" aria-hidden="true" /> Delete
            </button>
          </li>
        </ul>
        <p v-else class="muted empty" data-test="labels-empty">No labels yet.</p>
      </section>

      <section
        v-if="activeTab === 'system'"
        id="settings-panel-system"
        class="mn-card"
        role="tabpanel"
        aria-labelledby="settings-tab-system"
        tabindex="0"
        data-test="settings-panel-system"
      >
        <h2 class="mn-section-title">System</h2>
        <p class="muted">
          How this deployment is actually configured, read live. Every non-secret
          setting is here whether or not it can be changed from this page, with where
          its value came from. Nothing on this tab writes anything.
        </p>
        <p class="muted" data-test="system-secret-note">
          Secrets are never shown. The Codex credential is reported only by its mode,
          and a connection URL has its password masked so the host, port, and database
          stay readable while the credential does not.
        </p>

        <p
          v-if="systemLoading && !systemConfig"
          class="muted"
          data-test="system-loading"
        >
          Reading the live configuration…
        </p>

        <template v-else-if="systemConfig">
          <h3 class="mn-section-title sub">What this adds up to</h3>
          <dl v-if="backups" class="derived-list">
            <div class="derived-row">
              <dt>Latest automatic backup</dt>
              <dd data-test="latest-automatic-backup">
                {{ backups.available ? (backups.latest ?? 'None yet') : 'Unavailable' }}
              </dd>
            </div>
          </dl>
          <dl class="derived-list" data-test="system-derived">
            <div
              v-for="fact in systemConfig.derived"
              :key="fact.name"
              class="derived-row"
              :data-test="`system-derived-${fact.name}`"
            >
              <dt>{{ fact.label }}</dt>
              <dd>
                <strong>{{ fact.value }}</strong>
                <small v-if="fact.detail">{{ fact.detail }}</small>
              </dd>
            </div>
          </dl>

          <template v-for="group in systemGroups" :key="group.name">
            <h3 class="mn-section-title sub">{{ group.name }}</h3>
            <ul class="report-list" :data-test="`system-group-${group.name}`">
              <li
                v-for="report in group.rows"
                :key="report.name"
                class="report-row"
                :data-test="`system-setting-${report.name}`"
              >
                <span class="report-label">{{ report.label }}</span>
                <code class="report-value" :data-test="`system-value-${report.name}`">
                  {{ report.value ?? '—' }}
                </code>
                <span class="report-source" :data-test="`system-source-${report.name}`">
                  {{ report.source
                  }}<template v-if="!report.editable"> · not editable here</template>
                </span>
                <small v-if="report.note" class="report-note">{{ report.note }}</small>
                <small
                  v-if="report.ignored_env_value"
                  class="report-ignored"
                  :data-test="`system-ignored-${report.name}`"
                >
                  {{ report.env_var }}={{ report.ignored_env_value }} is set and ignored
                  — remove the line from <code>.env</code> to stop it misleading the
                  next reader.
                </small>
              </li>
            </ul>
          </template>
        </template>
      </section>
    </div>

    <ConfirmDialog
      v-if="deleteTarget"
      :open="true"
      title="Delete label?"
      :message="`'${deleteTarget.name}' will be removed from all lists. Any Budget selections using it will become Unclassified.`"
      confirm-label="Delete"
      @update:open="deleteTarget = null"
      @confirm="confirmDelete"
    />
  </section>
</template>

<style scoped>
.settings-view {
  padding: 0;
}
.settings-body {
  --color-text: var(--color-text-muted);
  max-width: 760px;
  color: var(--color-text-muted);
}
.settings-link {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 12px;
  padding: 10px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  color: var(--color-text);
  text-decoration: none;
}
.settings-link:hover {
  background: var(--color-bg);
  border-color: var(--color-primary);
}
.settings-link small {
  display: block;
  color: var(--color-text-muted);
  font-size: 12px;
  margin-top: 2px;
}
.agent-tool-list {
  display: grid;
  gap: 12px;
  margin-top: 12px;
}
.configuration-options {
  display: grid;
  gap: 10px;
  margin: 12px 0;
  padding: 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
}
.configuration-options label {
  display: flex;
  align-items: center;
  gap: 8px;
}
.agent-tool-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
}
.agent-tool-row input {
  margin-top: 3px;
}
.agent-tool-row small {
  display: block;
  margin-top: 3px;
  color: var(--color-text-muted);
}
.agent-tool-row .tool-unavailable {
  color: var(--color-danger);
}
.sandbox-choice {
  display: grid;
  gap: 8px;
}
.sandbox-choice > small {
  display: block;
  color: var(--color-text-muted);
}
.sandbox-choice > .tool-unavailable {
  color: var(--color-danger);
}
.error {
  color: var(--color-danger);
}
.muted {
  color: var(--color-text-muted);
  font-size: 13px;
}
.mn-section-title.sub {
  margin-top: 20px;
  font-size: 13px;
}
.setting-list {
  display: grid;
  gap: 10px;
  margin-top: 12px;
}
.report-list {
  list-style: none;
  margin: 10px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.derived-list {
  display: grid;
  gap: 8px;
  margin: 10px 0 0;
}
.derived-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 2fr);
  gap: 10px;
  padding: 8px 11px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  font-size: 13px;
}
.derived-row dt {
  color: var(--color-text-muted);
}
.derived-row dd {
  margin: 0;
}
.derived-row small {
  display: block;
  margin-top: 3px;
  color: var(--color-text-muted);
  font-size: 11px;
}
.report-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.6fr) auto;
  align-items: baseline;
  gap: 8px 10px;
  padding: 8px 11px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  font-size: 13px;
}
.report-value {
  min-width: 0;
  overflow-wrap: anywhere;
  font-size: 12px;
}
.report-source {
  color: var(--color-text-muted);
  font-size: 11px;
  white-space: nowrap;
}
.report-note,
.report-ignored {
  grid-column: 1 / -1;
  color: var(--color-text-muted);
  font-size: 11px;
}
.report-ignored {
  color: var(--color-danger);
}
.mn-card {
  margin-bottom: 20px;
  background: var(--color-bg);
}
.tabs {
  display: flex;
  gap: 2px;
  min-width: 0;
  margin-bottom: 16px;
  border-bottom: 1px solid var(--color-border);
}
.tab {
  padding: 7px 14px;
  font-size: 13px;
  font-weight: 600;
  border: none;
  border-bottom: 2px solid transparent;
  border-radius: var(--radius-sm) var(--radius-sm) 0 0;
  background: transparent;
  color: var(--color-text-muted);
  cursor: pointer;
  margin-bottom: -1px;
  transition:
    color 120ms ease,
    background-color 120ms ease;
}
.tab:hover {
  color: var(--color-text);
  background: var(--color-primary-tint);
}
.tab.active,
.tab.active:hover {
  color: var(--color-accent-strong);
  border-bottom-color: var(--color-accent-strong);
  background: transparent;
}
[role='tabpanel']:focus-visible {
  outline: 2px solid var(--color-accent-strong);
  outline-offset: 2px;
}
.label-create {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 12px;
}
.label-name-input {
  flex: 1;
  min-width: 0;
}
.label-color-input {
  width: 40px;
  height: 30px;
  padding: 0;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: transparent;
  cursor: pointer;
}
.label-list {
  list-style: none;
  margin: 14px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.label-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
}
.label-preview {
  flex: 0 0 auto;
}
.label-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.usage {
  color: var(--color-text-muted);
  font-size: 12px;
}
.empty {
  margin-top: 12px;
}
</style>
