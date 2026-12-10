/**
 * Forecast date-span presets (feature #0027 / story #0031).
 *
 * The chosen span bounds both the chart's X axis and the grid's row set. Each
 * preset yields an inclusive start/end; the view passes it to ``GET
 * /api/forecast`` via the store, so a span change always refetches and the
 * server re-projects the daily balances across the new span.
 */

export type SpanPreset = '30' | '90' | 'ytd' | '12mo' | 'custom'

export interface SpanPresetOption {
  key: SpanPreset
  label: string
}

export const SPAN_PRESETS: SpanPresetOption[] = [
  { key: '30', label: '30 days' },
  { key: '90', label: '90 days' },
  { key: 'ytd', label: 'Year to date' },
  { key: '12mo', label: 'Next 12 months' },
  { key: 'custom', label: 'Custom' },
]

export interface ForecastSpanRange {
  start: string
  end: string
}

/** Local-date ISO string (yyyy-mm-dd), avoiding UTC date-shift near midnight. */
export function iso(d: Date): string {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

function addDays(d: Date, n: number): Date {
  const out = new Date(d)
  out.setDate(out.getDate() + n)
  return out
}

/**
 * The inclusive date range for a preset relative to *now*:
 *
 * - **30 / 90 days** — today through today + N - 1.
 * - **year to date** — Jan 1 of this year through today.
 * - **next 12 months** — today through the same date next year.
 * - **custom** — the explicit range, returned verbatim (falls back to 30 days).
 */
export function forecastSpan(
  preset: SpanPreset,
  now: Date,
  custom?: ForecastSpanRange,
): ForecastSpanRange {
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  switch (preset) {
    case '30':
      return { start: iso(today), end: iso(addDays(today, 29)) }
    case '90':
      return { start: iso(today), end: iso(addDays(today, 89)) }
    case 'ytd':
      return {
        start: iso(new Date(today.getFullYear(), 0, 1)),
        end: iso(today),
      }
    case '12mo': {
      const end = new Date(today)
      end.setMonth(end.getMonth() + 12)
      return { start: iso(today), end: iso(end) }
    }
    case 'custom':
    default:
      return custom ?? { start: iso(today), end: iso(addDays(today, 29)) }
  }
}
