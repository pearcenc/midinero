import { beforeEach, describe, expect, it, vi } from 'vitest'

import { searchLedger } from '@/api/ledgerSearch'
import { request } from '@/api/client'

vi.mock('@/api/client', () => ({
  request: vi.fn(),
  jsonInit: vi.fn(),
}))

const mockedRequest = vi.mocked(request)

describe('searchLedger', () => {
  beforeEach(() => {
    mockedRequest.mockReset()
    mockedRequest.mockResolvedValue({
      entries: [],
      total_matches: 0,
      total_sum: '0',
      prev_cursor: null,
      next_cursor: null,
    })
  })

  it('builds the endpoint with only the filters that are set', async () => {
    await searchLedger({ q: 'coffee', account_id: 3, kind: 'deposit' })
    expect(mockedRequest).toHaveBeenCalledWith(
      '/api/ledger/search?q=coffee&account_id=3&kind=deposit&limit=100',
    )
  })

  it('omits empty filters and sends date/amount/label', async () => {
    await searchLedger({
      date_from: '2026-08-01',
      date_to: '2026-08-31',
      amount_min: '-120',
      amount_max: '20',
      label: 'dining',
      before: '2026-08-15:123',
      limit: 50,
    })
    expect(mockedRequest).toHaveBeenCalledWith(
      '/api/ledger/search?date_from=2026-08-01&date_to=2026-08-31&amount_min=-120&amount_max=20&label=dining&before=2026-08-15%3A123&limit=50',
    )
  })

  it('returns the page payload', async () => {
    const payload = {
      entries: [{ id: 1, payee: 'X' }],
      total_matches: 1,
      total_sum: '-5.00',
      prev_cursor: null,
      next_cursor: null,
    }
    mockedRequest.mockResolvedValue(payload)
    await expect(searchLedger()).resolves.toEqual(payload)
  })
})
