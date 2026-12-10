import { describe, expect, it, vi } from 'vitest'
import type { APIRequestContext } from '@playwright/test'
import { assertApiTarget, guardApiContext } from '../../e2e/api-target'

const frontend = 'http://127.0.0.1:15173',
  backend = 'http://127.0.0.1:18800'
describe('browser test API boundary', () => {
  it('rejects a hardcoded dev API before invoking the request transport', () => {
    const post = vi.fn()
    const request = { post } as unknown as APIRequestContext
    guardApiContext(request, frontend, backend)
    expect(() => request.post('http://127.0.0.1:8000/api/accounts')).toThrow(
      'off-target',
    )
    expect(post).not.toHaveBeenCalled()
    request.post(`${backend}/api/accounts`)
    expect(post).toHaveBeenCalledTimes(1)
  })
  it('allows the configured backend and relative frontend routes', () => {
    expect(() =>
      assertApiTarget(`${backend}/test-support/clear-db`, frontend, backend),
    ).not.toThrow()
    expect(() => assertApiTarget('/api/accounts', frontend, backend)).not.toThrow()
    expect(() =>
      assertApiTarget('/report-runtime/manifest.json', frontend, backend),
    ).not.toThrow()
    expect(() =>
      assertApiTarget('http://127.0.0.1:8000/test-support/clear-db', frontend, backend),
    ).toThrow('off-target')
  })
})
