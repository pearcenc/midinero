import { request } from './client'

import type { Identity } from './types'

/**
 * Fetch the requester's resolved identity (feature #0183).
 *
 * One call, made once at app startup. The response carries the display name,
 * the role, and whether the tailnet proxy asserted an identity — never a login,
 * a header value, or the configured role map.
 */
export function getIdentity(): Promise<Identity> {
  return request('/api/identity')
}
