/**
 * Typed API wrapper for the Cash Flow Forecast (feature #0027, story #0028).
 *
 * ``GET /api/forecast`` is the single forward projection the chart (#0029) and
 * grid (#0030) both read from. Amounts arrive as JSON-safe decimal strings; the
 * client parses them only for display (see money.ts).
 */
import { request } from './client'
import type { ForecastResponse } from './types'

export async function getForecast(
  start: string,
  end: string,
  payoffsToday = false,
): Promise<ForecastResponse> {
  const params = new URLSearchParams({ start, end })
  if (payoffsToday) params.set('payoffs_today', 'true')
  return request(`/api/forecast?${params.toString()}`)
}
