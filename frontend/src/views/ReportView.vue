<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ChevronLeft,
  ChevronRight,
  Download,
  FileText,
  ListChecks,
  Printer,
  RefreshCw,
} from '@lucide/vue'

import {
  getSessionReport,
  getReportRevision,
  getReportSource,
  postRenderResult,
  reportFrameUrl,
} from '@/api/reports'
import type { RenderDiagnostic, ReportRevision } from '@/api/reports'
import { useServerRefresh } from '@/stores/dataSync'
import TitleBarActions from '@/components/TitleBarActions.vue'
import { usePrivacyStore } from '@/stores/privacy'
import { buildDownload, downloadName, fetchRuntime } from '@/utils/reportDownload'

const route = useRoute(),
  router = useRouter(),
  privacy = usePrivacyStore()
const report = ref<ReportRevision | null>(null),
  detail = ref<ReportRevision | null>(null)
const error = ref<string | null>(null),
  loading = ref(false),
  drawerOpen = ref(false),
  downloading = ref(false)
const liveTitle = ref(''),
  liveDiagnostics = ref<RenderDiagnostic[] | null>(null),
  blocked = ref(false)
const iframe = ref<HTMLIFrameElement | null>(null),
  frameSrc = ref<string | null>(null)
const sessionId = computed(() => Number(route.params.sessionId))
const title = computed(() => liveTitle.value || detail.value?.title || 'Session report')
const diagnostics = computed(
  () => liveDiagnostics.value ?? detail.value?.render_diagnostics ?? [],
)
const findings = computed(() => detail.value?.review_findings ?? [])
const issueCount = computed(() => diagnostics.value.length + findings.value.length)
const position = computed(
  () =>
    report.value?.revisions.findIndex((r) => r.revision === detail.value?.revision) ??
    -1,
)
const status = computed(() =>
  blocked.value
    ? 'blocked'
    : liveDiagnostics.value === null
      ? detail.value?.render_status
      : diagnostics.value.some((d) => d.level === 'error')
        ? 'errors'
        : diagnostics.value.length
          ? 'warnings'
          : 'ok',
)
const labels: Record<string, string> = {
  ok: 'Rendered',
  warnings: 'Warnings',
  errors: 'Errors',
  pending: 'Rendering…',
  not_rendered: 'Not verified',
  blocked: 'Blocked',
}
let channel = '',
  loadCount = 0,
  announced = false,
  requestId = 0
let graceTimer: ReturnType<typeof setTimeout> | undefined

function loadFrame(): void {
  clearTimeout(graceTimer)
  blocked.value = false
  liveDiagnostics.value = null
  liveTitle.value = ''
  loadCount = 0
  announced = false
  channel = crypto.randomUUID().replaceAll('-', '')
  frameSrc.value = detail.value
    ? reportFrameUrl(
        sessionId.value,
        detail.value.revision,
        channel,
        privacy.maskEnabled,
      )
    : null
}
async function load(passive = false): Promise<void | false> {
  const request = ++requestId
  if (!passive) {
    clearTimeout(graceTimer)
    channel = ''
    frameSrc.value = null
    report.value = null
    detail.value = null
    error.value = null
    loading.value = true
  }
  try {
    const id = sessionId.value
    if (!Number.isSafeInteger(id) || id < 1) throw new Error('Invalid report session')
    const loaded = await getSessionReport(id)
    const selected = Number(route.query.revision)
    const shown =
      loaded &&
      Number.isSafeInteger(selected) &&
      selected > 0 &&
      (!passive || !route.query.render) &&
      selected !== loaded.revision
        ? await getReportRevision(id, selected)
        : loaded
    if (request !== requestId) return
    const changed =
      detail.value?.report_id !== shown?.report_id ||
      detail.value?.revision !== shown?.revision
    report.value = loaded
    detail.value = shown
    if (!passive || changed) loadFrame()
  } catch (err) {
    if (request === requestId)
      error.value = err instanceof Error ? err.message : String(err)
    return false
  } finally {
    if (request === requestId) loading.value = false
  }
}
watch(
  () => [route.params.sessionId, route.query.revision, route.query.render],
  () => void load(),
  { immediate: true },
)
watch(() => privacy.maskEnabled, loadFrame)
useServerRefresh(
  () => load(true),
  'database',
  () => loading.value,
)

async function renderFinished(
  items: RenderDiagnostic[],
  navigated = false,
): Promise<void> {
  if (!detail.value) return
  const id = sessionId.value,
    revision = detail.value.revision,
    activeChannel = channel
  liveDiagnostics.value = items
  if (navigated) {
    blocked.value = true
    frameSrc.value = null
  }
  try {
    const result = await postRenderResult(id, revision, items, navigated)
    if (activeChannel === channel && detail.value?.revision === revision)
      detail.value.render_status = result.status
  } catch (err) {
    if (activeChannel === channel)
      error.value = err instanceof Error ? err.message : String(err)
  }
}
function onFrameLoad(): void {
  loadCount += 1
  clearTimeout(graceTimer)
  if (loadCount > 1) {
    void renderFinished(
      [
        {
          level: 'error',
          kind: 'navigation',
          message: 'The report tried to leave its document.',
        },
      ],
      true,
    )
    return
  }
  graceTimer = setTimeout(() => {
    if (!announced)
      void renderFinished(
        [
          {
            level: 'error',
            kind: 'resource',
            message:
              'The report could not be rendered safely. Check the review findings or try reloading.',
          },
        ],
        true,
      )
  }, 1500)
}
function onMessage(event: MessageEvent): void {
  if (!iframe.value?.contentWindow || event.source !== iframe.value.contentWindow)
    return
  const data = event.data
  if (!data || data.source !== 'mn-bridge' || data.channel !== channel) return
  if (data.type === 'loaded') {
    announced = true
    clearTimeout(graceTimer)
  }
  if (data.type === 'diagnostics' && Array.isArray(data.diagnostics)) {
    announced = true
    clearTimeout(graceTimer)
    if (typeof data.title === 'string') liveTitle.value = data.title.slice(0, 200)
    const safe: RenderDiagnostic[] = data.diagnostics
      .slice(0, 100)
      .filter(
        (d: unknown) =>
          d !== null &&
          typeof d === 'object' &&
          ['error', 'warn'].includes((d as RenderDiagnostic).level) &&
          typeof (d as RenderDiagnostic).message === 'string' &&
          typeof (d as RenderDiagnostic).kind === 'string',
      )
      .map((d: RenderDiagnostic) => ({
        level: d.level,
        kind: d.kind.slice(0, 40) || 'error',
        message: d.message.slice(0, 1000),
        ...(Number.isInteger(d.line) && d.line! > 0 ? { line: d.line } : {}),
      }))
    void renderFinished(
      safe,
      safe.some((d) => d.kind === 'navigation'),
    )
  }
}
function step(delta: number): void {
  const next = report.value?.revisions[position.value + delta]
  if (next) void router.replace({ query: { revision: next.revision } })
}
function print(): void {
  iframe.value?.contentWindow?.postMessage({ channel, type: 'print' }, '*')
}
async function download(): Promise<void> {
  if (!detail.value) return
  downloading.value = true
  error.value = null
  const id = sessionId.value,
    revision = detail.value.revision,
    masked = privacy.maskEnabled,
    filename = downloadName(title.value, revision)
  try {
    const [source, runtime] = await Promise.all([
      getReportSource(id, revision),
      fetchRuntime(),
    ])
    const html = buildDownload(source.content, runtime, masked)
    const url = URL.createObjectURL(
      new Blob([html], { type: 'text/html;charset=utf-8' }),
    )
    const link = document.createElement('a')
    link.href = url
    link.download = filename
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    downloading.value = false
  }
}
onMounted(() => window.addEventListener('message', onMessage))
onBeforeUnmount(() => {
  ++requestId
  clearTimeout(graceTimer)
  window.removeEventListener('message', onMessage)
})
</script>

<template>
  <section class="report-view" data-test="report-view">
    <header class="mn-title-bar">
      <h1 class="mn-page-title report-title">
        <FileText :size="18" aria-hidden="true" /><span data-test="report-title">{{
          title
        }}</span>
      </h1>
      <TitleBarActions />
    </header>
    <div v-if="detail && report" class="report-toolbar">
      <button
        class="mn-btn mn-btn--sm"
        aria-label="Previous revision"
        data-test="report-prev"
        :disabled="position <= 0"
        @click="step(-1)"
      >
        <ChevronLeft :size="14" />
      </button>
      <span data-test="report-position"
        >Revision {{ detail.revision }} · {{ position + 1 }}/{{
          report.revisions.length
        }}</span
      >
      <button
        class="mn-btn mn-btn--sm"
        aria-label="Next revision"
        data-test="report-next"
        :disabled="position >= report.revisions.length - 1"
        @click="step(1)"
      >
        <ChevronRight :size="14" />
      </button>
      <span class="report-status" data-test="report-status">{{
        labels[status ?? 'pending'] ?? status
      }}</span>
      <div class="report-actions">
        <button
          class="mn-btn mn-btn--sm"
          :aria-pressed="drawerOpen"
          aria-label="Review and render details"
          data-test="report-diagnostics-toggle"
          @click="drawerOpen = !drawerOpen"
        >
          <ListChecks :size="14" /> Details ({{ issueCount }})
        </button>
        <button
          class="mn-btn mn-btn--sm"
          :disabled="!frameSrc"
          aria-label="Print report"
          data-test="report-print"
          @click="print"
        >
          <Printer :size="14" /> Print
        </button>
        <button
          class="mn-btn mn-btn--sm"
          :disabled="downloading || blocked"
          aria-label="Download report as HTML"
          data-test="report-download"
          @click="download"
        >
          <Download :size="14" /> {{ downloading ? 'Preparing…' : 'Download' }}
        </button>
        <button
          class="mn-btn mn-btn--sm"
          aria-label="Reload report"
          data-test="report-reload"
          @click="loadFrame"
        >
          <RefreshCw :size="14" />
        </button>
      </div>
    </div>
    <p v-if="error" class="mn-error report-error" data-test="report-error">
      {{ error }}
    </p>
    <section
      v-if="drawerOpen && detail"
      class="report-drawer"
      data-test="report-drawer"
    >
      <p v-if="!issueCount">No review findings or render problems.</p>
      <ul v-else>
        <li v-for="(finding, i) in findings" :key="`f-${i}`" data-test="report-finding">
          <strong>Review · line {{ finding.line }}</strong> {{ finding.message }}
        </li>
        <li
          v-for="(diagnostic, i) in diagnostics"
          :key="`d-${i}`"
          data-test="report-diagnostic"
        >
          <strong
            >{{ diagnostic.kind
            }}<template v-if="diagnostic.line">
              · line {{ diagnostic.line }}</template
            ></strong
          >
          {{ diagnostic.message }}
        </li>
      </ul>
    </section>
    <div class="report-body">
      <p v-if="loading" class="report-empty">Loading report…</p>
      <div v-else-if="!detail" class="report-empty" data-test="report-empty">
        <FileText :size="28" />
        <p>No report yet. Ask the assistant to create a report for this chat.</p>
      </div>
      <div v-else-if="blocked" class="report-empty" data-test="report-blocked">
        <p>This report could not be displayed safely.</p>
        <button class="mn-btn" @click="loadFrame">Reload report</button>
      </div>
      <iframe
        v-else-if="frameSrc"
        :key="frameSrc"
        ref="iframe"
        :src="frameSrc"
        class="report-frame"
        sandbox="allow-scripts allow-modals"
        referrerpolicy="no-referrer"
        title="Report"
        data-test="report-frame"
        @load="onFrameLoad"
      />
    </div>
  </section>
</template>

<style scoped>
.report-view {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-width: 0;
  background: var(--color-bg);
}
.report-title {
  min-width: 0;
}
.report-title span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.report-toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--color-border);
  font-size: 12px;
  color: var(--color-text-muted);
}
.report-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
  margin-left: auto;
}
.report-status {
  border: 1px solid var(--color-border);
  border-radius: 999px;
  padding: 2px 8px;
}
.report-error {
  margin: 8px 12px;
}
.report-drawer {
  max-height: 30%;
  overflow: auto;
  padding: 8px 12px;
  background: var(--color-surface);
  font-size: 12px;
}
.report-drawer ul {
  padding-left: 16px;
}
.report-drawer li {
  margin-bottom: 8px;
  overflow-wrap: anywhere;
}
.report-body {
  flex: 1;
  min-height: 0;
  display: flex;
}
.report-frame {
  flex: 1;
  width: 100%;
  height: 100%;
  border: 0;
  background: white;
}
.report-empty {
  margin: auto;
  padding: 24px;
  text-align: center;
  color: var(--color-text-muted);
}
</style>
