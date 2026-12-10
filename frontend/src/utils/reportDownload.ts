/** Offline reports retain an opaque inner sandbox and block navigation (#0371). */
export const DOWNLOAD_CSP =
  "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; frame-src 'none'; worker-src 'none'; object-src 'none'; media-src 'none'; form-action 'none'; base-uri 'none'"
export type RuntimeFiles = Map<string, string>
const scriptText = (code: string) => code.replace(/<\/(script)/gi, '<\\/$1')
const attribute = (text: string) =>
  text
    .replaceAll('&', '&amp;')
    .replaceAll('"', '&quot;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')

export function buildDownload(
  content: string,
  runtime: RuntimeFiles,
  masked: boolean,
): string {
  for (const required of ['/report-runtime/bridge.js', '/report-runtime/report.css']) {
    if (!runtime.has(required)) throw new Error('The report runtime is incomplete')
  }
  const doc = new DOMParser().parseFromString(content, 'text/html')
  for (const script of doc.querySelectorAll('script[src]')) {
    const code = runtime.get(script.getAttribute('src') ?? '')
    if (code === undefined) throw new Error('A report resource is unavailable offline')
    const inline = doc.createElement('script')
    inline.textContent = scriptText(code)
    script.replaceWith(inline)
  }
  for (const link of doc.querySelectorAll('link[rel="stylesheet"]')) {
    const css = runtime.get(link.getAttribute('href') ?? '')
    if (css === undefined) throw new Error('A report stylesheet is unavailable offline')
    const style = doc.createElement('style')
    style.textContent = css.replace(/<\/style/gi, '<\\/style')
    link.replaceWith(style)
  }
  const config = doc.createElement('script')
  config.textContent = `window.__mnConfig=${JSON.stringify({ mask: masked, channel: 'download' })};`
  const style = doc.createElement('style')
  style.textContent = runtime
    .get('/report-runtime/report.css')!
    .replace(/<\/style/gi, '<\\/style')
  const bridge = doc.createElement('script')
  bridge.textContent = scriptText(runtime.get('/report-runtime/bridge.js')!)
  doc.head.prepend(config, style, bridge)
  const inner = '<!doctype html>' + doc.documentElement.outerHTML
  return `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${attribute(DOWNLOAD_CSP)}"><title>Saved report</title><style>html,body{margin:0;height:100%}iframe{width:100%;height:calc(100% - 40px);border:0}button{margin:8px}</style></head><body><button id="print">Print report</button><iframe id="report-child" title="Saved report document" sandbox="allow-scripts allow-modals" referrerpolicy="no-referrer" srcdoc="${attribute(inner)}"></iframe><script>document.getElementById('print').addEventListener('click',()=>document.getElementById('report-child').contentWindow.postMessage({channel:'download',type:'print'},'*'));</script></body></html>`
}
export function downloadName(title: string | null, revision: number): string {
  const slug = (title ?? 'report')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 60)
  return `${slug || 'report'}-r${revision}.html`
}
export async function fetchRuntime(): Promise<RuntimeFiles> {
  const response = await fetch('/report-runtime/manifest.json')
  if (!response.ok) throw new Error('Could not load the report runtime')
  const manifest = (await response.json()) as {
    files: { path: string; sha256: string }[]
  }
  const files: RuntimeFiles = new Map()
  for (const entry of manifest.files) {
    if (
      !/^\/report-runtime\/[A-Za-z0-9._-]+$/.test(entry.path) ||
      !/^[a-f0-9]{64}$/.test(entry.sha256)
    )
      throw new Error('Invalid report runtime manifest')
    const asset = await fetch(entry.path)
    if (!asset.ok) throw new Error('Could not load a report runtime asset')
    const bytes = await asset.arrayBuffer()
    const digest = Array.from(
      new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)),
      (b) => b.toString(16).padStart(2, '0'),
    ).join('')
    if (digest !== entry.sha256)
      throw new Error('Report runtime integrity check failed')
    files.set(entry.path, new TextDecoder().decode(bytes))
  }
  return files
}
