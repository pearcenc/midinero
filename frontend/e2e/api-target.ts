import type { APIRequestContext } from '@playwright/test'

/** Refuse API setup/cleanup against any server outside this scenario (#0373). */
export function assertApiTarget(url: string, frontend: string, backend: string): void {
  const target = new URL(url, frontend)
  if (!/^\/(?:api|test-support)(?:\/|$)/.test(target.pathname)) return
  if (![new URL(frontend).origin, new URL(backend).origin].includes(target.origin))
    throw new Error(
      `Refusing off-target test API request to ${target.origin}; expected ${new URL(backend).origin} or the test frontend`,
    )
}

export function guardApiContext(
  context: APIRequestContext,
  frontend: string,
  backend: string,
): void {
  for (const method of ['fetch', 'get', 'post', 'put', 'patch', 'delete', 'head']) {
    const original: unknown = Reflect.get(context, method)
    if (typeof original !== 'function') continue
    Reflect.set(context, method, (...args: unknown[]) => {
      const input = args[0]
      const url =
        typeof input === 'string'
          ? input
          : input &&
              typeof input === 'object' &&
              'url' in input &&
              typeof input.url === 'function'
            ? String(input.url())
            : null
      if (url === null) throw new Error('Unknown test request URL')
      assertApiTarget(url, frontend, backend)
      return Reflect.apply(original, context, args)
    })
  }
}
