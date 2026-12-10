/**
 * What the user sees when the backend will not start, or stops (story #0312).
 *
 * Not a modal error box. A dialog blocks the process that raised it, which
 * makes the failure path the one path nothing can drive; and the thing being
 * replaced here is a *blank window*, so the answer belongs in the window. The
 * page is generated rather than shipped as a file so it cannot itself be the
 * missing asset that produced the failure.
 */

/** @param {string} value */
function escapeHtml(value) {
  return value
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
}

/**
 * @param {{ title: string, reason: string, logPath: string }} options
 * @returns {string}
 */
export function failurePageHtml({ title, reason, logPath }) {
  return `<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>${escapeHtml(title)}</title>
<style>
  :root { color-scheme: light dark; }
  body { font: 14px/1.5 -apple-system, system-ui, sans-serif; margin: 0;
         padding: 48px; max-width: 680px; }
  h1 { font-size: 18px; margin: 0 0 12px; }
  p { margin: 0 0 12px; }
  code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
         font-size: 13px; word-break: break-all; }
</style>
</head>
<body>
  <h1 data-test="failure-title">${escapeHtml(title)}</h1>
  <p data-test="failure-reason">${escapeHtml(reason)}</p>
  <p>Its output was written to:</p>
  <p><code data-test="failure-log-path">${escapeHtml(logPath)}</code></p>
</body>
</html>`
}

/**
 * The page as something `loadURL` accepts, with no file on disk to go missing.
 * @param {{ title: string, reason: string, logPath: string }} options
 */
export function failurePageUrl(options) {
  return `data:text/html;charset=utf-8,${encodeURIComponent(failurePageHtml(options))}`
}
