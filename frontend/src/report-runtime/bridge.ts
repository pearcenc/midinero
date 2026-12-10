/**
 * The report bridge (#0369): the host's script inside the sandboxed frame.
 *
 * The frame route injects it right after `<head>`, so it runs before any of the
 * report's own scripts. It provides the `mn` helpers, collects render
 * diagnostics until the page settles and posts them to the pane, prints on the
 * pane's request, and stubs the dialogs a report may not open. It talks to the
 * parent only by `postMessage`, tagged with the channel token the pane put in
 * the frame URL's fragment. A downloaded report runs it standalone, configured
 * by `window.__mnConfig`.
 *
 * Built as a classic IIFE by `report-runtime.plugin.ts`; never a module.
 */
import { formatUsd, maskFormatted } from '@/utils/moneyFormat'

type Level = 'error' | 'warn'
type Diagnostic = {
  level: Level
  kind: string
  message: string
  line?: number
  column?: number
}

type EChartsInstance = {
  setOption(option: unknown, notMerge?: boolean): void
  getOption(): Record<string, unknown>
  resize(size?: { width?: number | 'auto'; height?: number | 'auto' }): void
  on(event: string, handler: () => void): void
  getZr(): { refreshImmediately(): void }
}
type EChartsGlobal = {
  init(el: HTMLElement, theme?: string, opts?: Record<string, unknown>): EChartsInstance
  registerTheme(name: string, theme: Record<string, unknown>): void
}
type ChartEntry = {
  instance: EChartsInstance
  el: HTMLElement
  line?: number
  finished: boolean
}

declare global {
  interface Window {
    mn: unknown
    echarts?: EChartsGlobal
    __mnConfig?: { mask?: boolean; channel?: string }
  }
}

const MAX_DIAGNOSTICS = 100
const MAX_MESSAGE = 1000
const SETTLE_LIMIT_MS = 4000
const IDLE_MS = 150
/** Letter paper, 0.5in side and 0.6in top/bottom margins, at 96 CSS px/in. */
const PRINT_WIDTH_PX = 7.5 * 96
const PRINT_HEIGHT_PX = 9.8 * 96
const THEME = 'midinero'
const PALETTE = [
  '#2563eb',
  '#f97316',
  '#0f766e',
  '#7c3aed',
  '#db2777',
  '#65a30d',
  '#0891b2',
  '#b45309',
  '#475569',
]

function readConfig(): { channel: string | null; mask: boolean } {
  const params = new URLSearchParams(window.location.hash.replace(/^#/, ''))
  const standalone = window.__mnConfig
  return {
    channel: params.get('mn') ?? standalone?.channel ?? null,
    mask: params.get('mask') === '1' || standalone?.mask === true,
  }
}

const config = readConfig()
// Stack traces name the document without its query in WebKit, with it in
// Chromium, so frames are matched on the path alone.
const documentUrl = window.location.href.split(/[?#]/)[0]
const diagnostics: Diagnostic[] = []
const charts: ChartEntry[] = []
const nativePrint = window.print.bind(window)
let themeRegistered = false
let posted = false

function record(diagnostic: Diagnostic): void {
  if (diagnostics.length >= MAX_DIAGNOSTICS) return
  diagnostics.push({
    ...diagnostic,
    message: String(diagnostic.message).slice(0, MAX_MESSAGE),
  })
}

/** The report.html line of the first stack frame inside the document itself. */
function documentLine(stack: string | undefined): number | undefined {
  for (const frame of (stack ?? '').split('\n')) {
    const at = frame.lastIndexOf(documentUrl)
    if (at === -1) continue
    const match = /:(\d+):\d+\)?\s*$/.exec(frame.slice(at + documentUrl.length))
    if (match) return Number(match[1])
  }
  return undefined
}

function describe(el: Element): string {
  const id = el.id ? `#${el.id}` : ''
  const cls =
    typeof el.className === 'string' && el.className
      ? `.${el.className.trim().split(/\s+/).join('.')}`
      : ''
  return `<${el.tagName.toLowerCase()}${id}${cls}>`
}

// ---- collection ---------------------------------------------------------------

window.addEventListener(
  'error',
  (event: Event) => {
    if (event instanceof ErrorEvent) {
      const inDocument =
        !event.filename || event.filename.split(/[?#]/)[0] === documentUrl
      const error = event.error as { stack?: string } | undefined
      // WebKit hides an inline script's error inside an opaque-origin frame.
      const muted = event.message === 'Script error.' && !event.lineno
      record({
        level: 'error',
        kind: 'error',
        message: muted
          ? 'a script threw, but this browser hides the details in a sandboxed frame ' +
            '(Safari does); look for a runtime error such as an undefined name'
          : event.message,
        line: muted
          ? undefined
          : inDocument
            ? event.lineno
            : documentLine(error?.stack),
        column: muted ? undefined : inDocument ? event.colno : undefined,
      })
      return
    }
    const target = event.target as Element | null
    if (target && target !== (window as unknown)) {
      const ref = target.getAttribute('src') ?? target.getAttribute('href') ?? ''
      record({
        level: 'error',
        kind: 'resource',
        message: `failed to load ${describe(target)} ${ref}`,
      })
    }
  },
  true,
)

window.addEventListener('unhandledrejection', (event) => {
  const reason = event.reason as { message?: string; stack?: string } | undefined
  record({
    level: 'error',
    kind: 'rejection',
    message: `unhandled rejection: ${reason?.message ?? String(event.reason)}`,
    line: documentLine(reason?.stack),
  })
})

document.addEventListener('securitypolicyviolation', (event) => {
  record({
    level: 'error',
    kind: 'csp',
    message: `blocked by the report policy (${event.effectiveDirective}): ${event.blockedURI || 'inline'}`,
    line: event.lineNumber || undefined,
  })
})

for (const [method, level, kind] of [
  ['error', 'error', 'console_error'],
  ['warn', 'warn', 'console'],
] as const) {
  const original = console[method].bind(console)
  console[method] = (...args: unknown[]) => {
    record({
      level,
      kind,
      message: args.map((a) => (a instanceof Error ? a.message : String(a))).join(' '),
      line: documentLine(new Error().stack),
    })
    original(...args)
  }
}

function ignoredDialog(name: string) {
  return (...args: unknown[]) => {
    record({
      level: 'warn',
      kind: 'dialog',
      message: `${name}(${args.map(String).join(', ').slice(0, 80)}) was ignored: a report opens no dialogs`,
      line: documentLine(new Error().stack),
    })
    return name === 'confirm' ? false : name === 'prompt' ? null : undefined
  }
}
window.alert = ignoredDialog('alert') as typeof window.alert
window.confirm = ignoredDialog('confirm') as typeof window.confirm
window.prompt = ignoredDialog('prompt') as typeof window.prompt
window.print = ignoredDialog('print') as typeof window.print

// ---- the mn helpers --------------------------------------------------------------

function usd(value: unknown): string {
  const formatted = formatUsd(Number(value))
  return config.mask ? maskFormatted(formatted) : formatted
}

/** An ECharts formatter's value: a number, or a params object holding one. */
function formatterValue(input: unknown): unknown {
  if (input !== null && typeof input === 'object' && 'value' in input) {
    const value = (input as { value: unknown }).value
    return Array.isArray(value) ? value[value.length - 1] : value
  }
  return input
}

const MONTHS = [
  'Jan',
  'Feb',
  'Mar',
  'Apr',
  'May',
  'Jun',
  'Jul',
  'Aug',
  'Sep',
  'Oct',
  'Nov',
  'Dec',
]

const fmt = {
  usd: (input: unknown) => usd(formatterValue(input)),
  /** A fraction as a percentage: 0.256 -> "25.6%". */
  pct: (input: unknown) => `${(Number(formatterValue(input)) * 100).toFixed(1)}%`,
  /** "2026-03" or "2026-03-15" -> "Mar 2026". */
  month: (input: unknown) => {
    const match = /^(\d{4})-(\d{2})/.exec(String(formatterValue(input)))
    return match
      ? `${MONTHS[Number(match[2]) - 1] ?? match[2]} ${match[1]}`
      : String(input)
  },
}

function fillAmounts(root: ParentNode = document): void {
  root.querySelectorAll<HTMLElement>('[data-usd]').forEach((el) => {
    el.textContent = usd(el.dataset.usd)
  })
}

function data(id: string): unknown {
  const el = document.getElementById(id)
  if (!el) throw new Error(`mn.data: no element has id "${id}"`)
  return JSON.parse(el.textContent ?? '')
}

/**
 * Give the chart a viewBox of its rendered size, so print CSS can shrink it to
 * fit a narrower box instead of cutting it off.
 */
function fitToBox(el: HTMLElement): void {
  const svg = el.querySelector('svg')
  const width = svg?.getAttribute('width')
  const height = svg?.getAttribute('height')
  if (svg && width && height) svg.setAttribute('viewBox', `0 0 ${width} ${height}`)
}

function registerTheme(echarts: EChartsGlobal): void {
  if (themeRegistered) return
  const muted = '#5b6b7c'
  const border = '#d7e3f0'
  const axis = {
    axisLine: { lineStyle: { color: border } },
    axisTick: { lineStyle: { color: border } },
    axisLabel: { color: muted },
    splitLine: { lineStyle: { color: '#eef3f8' } },
  }
  echarts.registerTheme(THEME, {
    color: PALETTE,
    backgroundColor: 'transparent',
    textStyle: {
      fontFamily: getComputedStyle(document.body ?? document.documentElement)
        .fontFamily,
    },
    title: { textStyle: { color: '#1e2a38', fontSize: 14 } },
    legend: { textStyle: { color: muted } },
    categoryAxis: axis,
    valueAxis: axis,
    timeAxis: axis,
    logAxis: axis,
  })
  themeRegistered = true
}

function chart(
  target: string | HTMLElement,
  option: Record<string, unknown>,
): EChartsInstance {
  const line = documentLine(new Error().stack)
  const el =
    typeof target === 'string' ? document.querySelector<HTMLElement>(target) : target
  if (!el) throw new Error(`mn.chart: no element matches ${String(target)}`)
  const echarts = window.echarts
  if (!echarts) {
    throw new Error(
      'mn.chart: echarts is not loaded; add <script src="/report-runtime/echarts.min.js"></script> before this script',
    )
  }
  registerTheme(echarts)
  const instance = echarts.init(el, THEME, { renderer: 'svg' })
  const entry: ChartEntry = { instance, el, line, finished: false }
  instance.on('finished', () => {
    entry.finished = true
  })
  instance.setOption({ animation: false, ...option })
  charts.push(entry)
  return instance
}

window.mn = Object.freeze({
  chart,
  usd,
  fmt: Object.freeze(fmt),
  data,
  fillAmounts,
  version: 1,
})

// ---- settling and checks -----------------------------------------------------------

function hasData(option: Record<string, unknown>): boolean {
  const datasets = ([] as unknown[]).concat(option.dataset ?? [])
  if (
    datasets.some(
      (d) =>
        Array.isArray((d as { source?: unknown })?.source) &&
        (d as { source: unknown[] }).source.length > 0,
    )
  ) {
    return true
  }
  const series = ([] as unknown[]).concat(option.series ?? []) as Record<
    string,
    unknown
  >[]
  return series.some((s) => {
    const values = s?.data ?? s?.nodes
    return Array.isArray(values) ? values.length > 0 : values != null
  })
}

function checkCharts(): void {
  for (const { instance, el, line } of charts) {
    const where = `${describe(el)}`
    if (el.clientWidth === 0 || el.clientHeight === 0) {
      record({
        level: 'error',
        kind: 'chart',
        message: `chart ${where} has a zero-size container; give it a height`,
        line,
      })
    }
    const option = instance.getOption()
    if (([] as unknown[]).concat(option.series ?? []).length === 0) {
      record({
        level: 'error',
        kind: 'chart',
        message: `chart ${where} has no series`,
        line,
      })
    } else if (!hasData(option)) {
      record({
        level: 'error',
        kind: 'chart',
        message: `chart ${where} has no data`,
        line,
      })
    }
  }
}

function checkLayout(): void {
  const width = document.documentElement.clientWidth
  if (document.documentElement.scrollWidth > width + 1) {
    const wide: Element[] = []
    document.body?.querySelectorAll('*').forEach((el) => {
      if (
        wide.length < 3 &&
        el.getBoundingClientRect().right > width + 1 &&
        !wide.some((w) => w.contains(el))
      ) {
        wide.push(el)
      }
    })
    record({
      level: 'warn',
      kind: 'overflow',
      message: `the page is wider than the pane: ${wide.map(describe).join(', ') || 'content'} overflows`,
    })
  }
  const scale = PRINT_WIDTH_PX / Math.max(width, 1)
  document.querySelectorAll('.mn-keep').forEach((el) => {
    if (el.getBoundingClientRect().height * scale > PRINT_HEIGHT_PX) {
      record({
        level: 'warn',
        kind: 'keep',
        message: `${describe(el)} is taller than a printed page, so it cannot be kept on one page`,
      })
    }
  })
}

function post(message: Record<string, unknown>): void {
  if (!config.channel || window.parent === window) return
  window.parent.postMessage(
    { source: 'mn-bridge', channel: config.channel, ...message },
    '*',
  )
}

function settle(): void {
  const started = performance.now()
  const poll = () => {
    const waiting = charts.some((c) => !c.finished)
    if (waiting && performance.now() - started < SETTLE_LIMIT_MS) {
      window.setTimeout(poll, 50)
      return
    }
    window.setTimeout(() => {
      if (posted) return
      posted = true
      fillAmounts()
      checkCharts()
      checkLayout()
      post({
        type: 'diagnostics',
        diagnostics,
        title: document.title,
        charts: charts.length,
      })
    }, IDLE_MS)
  }
  poll()
}

document.addEventListener('DOMContentLoaded', () => fillAmounts())
window.addEventListener('load', () => {
  // Tells the pane this document is the one it loaded, not a navigation.
  post({ type: 'loaded' })
  settle()
})

// ---- printing --------------------------------------------------------------------------

/**
 * Size each chart for the printed page. The body is laid out at the printable
 * width for a moment, as print will lay it out, so a chart in a grid column is
 * measured at its printed column width rather than the pane's.
 */
function printCharts(): void {
  const body = document.body
  if (!body) return
  const saved = body.getAttribute('style')
  body.style.setProperty('width', `${PRINT_WIDTH_PX}px`, 'important')
  body.style.setProperty('max-width', 'none', 'important')
  body.style.setProperty('padding', '0', 'important')
  const widths = charts.map(({ el }) => el.clientWidth)
  const tables = splitTables.length ? new Map() : measureTables()
  if (saved === null) body.removeAttribute('style')
  else body.setAttribute('style', saved)
  splitForPrint(tables)
  charts.forEach(({ instance, el }, i) => {
    instance.resize({ width: widths[i] || PRINT_WIDTH_PX })
    // resize() redraws on the next frame; WebKit paints the print before it.
    instance.getZr().refreshImmediately()
    fitToBox(el)
  })
}

// WebKit does not repeat a table's <thead> on each printed page (Chromium and
// Gecko do), so for print it gets each long table as keep-together parts with
// their own copy of the header; a part that does not fit moves to the next
// page, so every page starts with a header. Parts are sized with a margin,
// because WebKit's printed rows run taller than the screen measures them, and
// the first is small so it stays under its heading.
const repeatsHeadersNatively = !(
  /AppleWebKit\//.test(navigator.userAgent) &&
  !/(Chrome|Chromium|CriOS|Edg|Firefox|FxiOS)\//.test(navigator.userAgent)
)
const splitTables: { original: HTMLTableElement; parts: HTMLTableElement[] }[] = []

/** Rows per printed page for each long table, measured at the printed width. */
function measureTables(): Map<HTMLTableElement, HTMLTableRowElement[][]> {
  const plans = new Map<HTMLTableElement, HTMLTableRowElement[][]>()
  if (repeatsHeadersNatively) return plans
  document.querySelectorAll<HTMLTableElement>('table').forEach((table) => {
    const head = table.tHead
    const rows = Array.from(table.tBodies).flatMap((body) => Array.from(body.rows))
    if (!head || table.getBoundingClientRect().height <= PRINT_HEIGHT_PX) return
    const header = head.getBoundingClientRect().height
    const room = (part: number) => (part === 0 ? 0.3 : 0.75) * PRINT_HEIGHT_PX - header
    const pages: HTMLTableRowElement[][] = [[]]
    let used = 0
    for (const row of rows) {
      const height = row.getBoundingClientRect().height
      if (used + height > room(pages.length - 1) && pages[pages.length - 1].length) {
        pages.push([])
        used = 0
      }
      pages[pages.length - 1].push(row)
      used += height
    }
    plans.set(table, pages)
  })
  return plans
}

function splitForPrint(plans: Map<HTMLTableElement, HTMLTableRowElement[][]>): void {
  plans.forEach((pages, table) => {
    const parts = pages.map((rows, i) => {
      const part = table.cloneNode(false) as HTMLTableElement
      part.removeAttribute('id')
      part.style.setProperty('break-inside', 'avoid')
      if (i === 0 && table.caption) part.append(table.caption.cloneNode(true))
      table
        .querySelectorAll(':scope > colgroup')
        .forEach((group) => part.append(group.cloneNode(true)))
      part.append(table.tHead!.cloneNode(true))
      const body = document.createElement('tbody')
      rows.forEach((row) => body.append(row.cloneNode(true)))
      part.append(body)
      if (i === pages.length - 1 && table.tFoot)
        part.append(table.tFoot.cloneNode(true))
      return part
    })
    table.replaceWith(...parts)
    splitTables.push({ original: table, parts })
  })
}

function rejoinTables(): void {
  for (const { original, parts } of splitTables.splice(0)) {
    parts[0].replaceWith(original)
    parts.slice(1).forEach((part) => part.remove())
  }
}

function screenCharts(): void {
  rejoinTables()
  for (const { instance, el } of charts) {
    el.querySelector('svg')?.removeAttribute('viewBox')
    instance.resize()
  }
}

window.addEventListener('beforeprint', printCharts)
window.addEventListener('afterprint', screenCharts)

window.addEventListener('message', (event) => {
  const message = event.data as { channel?: string; type?: string } | null
  if (event.source !== window.parent || !message || message.channel !== config.channel)
    return
  if (message.type === 'print') nativePrint()
})

export {}
