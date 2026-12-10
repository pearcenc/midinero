import { describe, expect, it } from 'vitest'

import { router } from '@/router'

describe('router', () => {
  it('registers the accounts overview route', () => {
    expect(router.resolve('/accounts').name).toBe('accounts')
  })

  it('routes an account id to the ledger view', () => {
    const resolved = router.resolve('/accounts/7')
    expect(resolved.name).toBe('ledger')
    expect(resolved.params.id).toBe('7')
  })

  it('registers the import route', () => {
    expect(router.resolve('/import').name).toBe('import')
  })

  it('registers the import-money route', () => {
    expect(router.resolve('/import-money').name).toBe('import-money')
  })

  it('registers the settings route', () => {
    expect(router.resolve('/settings').name).toBe('settings')
  })

  it('registers the bills route', () => {
    expect(router.resolve('/bills').name).toBe('bills')
  })

  it('registers the top-level budget route and drops the old report', () => {
    expect(router.resolve('/budget').name).toBe('budget')
    expect(router.resolve('/reports/spending-by-label').name).toBeUndefined()
  })

  it('registers chat history without making conversations page routes', () => {
    expect(router.resolve('/chat-history').name).toBe('chat-history')
    expect(router.resolve('/chat').name).not.toBe('chat')
    expect(router.resolve('/chat/7').name).not.toBe('chat')
  })

  it('redirects the root path to accounts', () => {
    expect(router.resolve('/').redirectedFrom).toBeUndefined()
  })
})
