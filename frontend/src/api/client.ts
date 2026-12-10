/**
 * Minimal typed fetch wrapper. Throws an Error with the backend's `detail`
 * message on non-2xx responses; returns `undefined` for 204 No Content.
 */
export async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, init)
  if (!resp.ok) {
    let detail = resp.statusText
    try {
      const body = (await resp.json()) as { detail?: unknown }
      if (body.detail != null) {
        detail =
          typeof body.detail === 'string'
            ? body.detail
            : typeof body.detail === 'object' &&
                'message' in body.detail &&
                typeof body.detail.message === 'string'
              ? body.detail.message
              : JSON.stringify(body.detail)
      }
    } catch {
      // non-JSON error body; keep the status text
    }
    throw new Error(detail)
  }
  if (resp.status === 204) {
    return undefined as T
  }
  return (await resp.json()) as T
}

export function jsonInit(method: string, payload: unknown): RequestInit {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  }
}
