import type { Page } from '@playwright/test'

/** Exercise the same authenticated request path as the desktop UI (#0389). */
export async function desktopRequest(
  page: Page,
  method: string,
  url: string,
  options?: { data: unknown },
) {
  const result = await page.evaluate(
    async ({ method, url, data }) => {
      const response = await fetch(url, {
        method,
        ...(data === undefined
          ? {}
          : {
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(data),
            }),
      })
      return { status: response.status, body: await response.text() }
    },
    { method, url, data: options?.data },
  )
  return {
    ok: () => result.status >= 200 && result.status < 300,
    json: async () => JSON.parse(result.body),
  }
}
