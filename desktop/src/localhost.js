/** Keep the desktop credential in the main process and on trusted requests (#0389). */
export const TOKEN_HEADER = 'X-midinero-Desktop-Token'

/**
 * @param {{ url: string, method: string, resourceType: string,
 *   webContentsId?: number, frame?: { parent: unknown, url: string } | null,
 *   requestHeaders: Record<string, string> }} details
 * @param {{ origin: string, windowId: number, token: string }} access
 * @returns {Record<string, string>}
 */
export function desktopRequestHeaders(details, { origin, windowId, token }) {
  const headers = Object.fromEntries(
    Object.entries(details.requestHeaders).filter(
      ([name]) => name.toLowerCase() !== TOKEN_HEADER.toLowerCase(),
    ),
  )
  const target = new URL(details.url)
  if (details.webContentsId !== windowId || target.origin !== origin) return headers

  const trustedPage =
    details.frame?.parent === null && details.frame.url.startsWith(`${origin}/`)
  const navigation = details.resourceType === 'mainFrame'
  // Sandboxed report frames may load their document and bundled runtime, but
  // must never acquire authenticated access to financial APIs (#0370/#0389).
  const reportResource =
    details.method === 'GET' &&
    (target.pathname.startsWith('/report-runtime/') ||
      /^\/api\/chat\/sessions\/[^/]+\/report\/revisions\/\d+\/frame$/.test(
        target.pathname,
      ))
  if (trustedPage || navigation || reportResource) headers[TOKEN_HEADER] = token
  return headers
}

/** Schemes the window itself produces: the failure page and saved-report downloads. */
const LOCAL_SCHEMES = new Set(['data:', 'blob:', 'devtools:'])

/**
 * Whether the application window may make this request at all (#0443). Only
 * the current backend's origin is reachable; an external link is opened in the
 * user's browser by the navigation handlers, never fetched by the window.
 *
 * @param {{ url: string }} details
 * @param {string} origin
 */
export function desktopRequestAllowed(details, origin) {
  let target
  try {
    target = new URL(details.url)
  } catch {
    return false
  }
  if (LOCAL_SCHEMES.has(target.protocol)) return true
  return origin !== '' && target.origin === origin
}
