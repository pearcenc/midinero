/**
 * End-date projection for finite recurring series (Phase 1).
 *
 * The backend owns cadence; this mirrors only the two primitives a form needs
 * to show the read-only "ends at" hint: calendar-month arithmetic (with
 * month-end clamping, matching `app.cadence.add_months`) and a day offset.
 * The per-frequency months/days step is served by `GET /api/recurring/frequencies`
 * (`end_step`), so the frequency list and step amounts are never duplicated here.
 */

/** Add `n` calendar months, clamping day-of-month to the target month's end. */
export function addMonths(d: Date, n: number, anchorDay?: number | null): Date {
  const date = new Date(d)
  const day = anchorDay ?? date.getDate()
  date.setDate(1)
  date.setMonth(date.getMonth() + n)
  const lastDay = new Date(date.getFullYear(), date.getMonth() + 1, 0).getDate()
  date.setDate(Math.min(day, lastDay))
  return date
}

export interface FrequencyStep {
  months: number
  days: number
}

/**
 * Project the last occurrence date of a finite series: the first due date plus
 * (`remaining - 1`) steps. `remaining` is the count of scheduled transactions.
 */
export function projectEnd(
  nextDate: string,
  step: FrequencyStep,
  remaining: number,
  anchorDay?: number | null,
): string {
  const next = new Date(`${nextDate}T00:00:00`)
  if (remaining <= 1) {
    return nextDate
  }
  const steps = remaining - 1
  const projected = addMonths(next, step.months * steps, step.months ? anchorDay : null)
  projected.setDate(projected.getDate() + step.days * steps)
  // Format as YYYY-MM-DD in local time.
  const y = projected.getFullYear()
  const m = String(projected.getMonth() + 1).padStart(2, '0')
  const dd = String(projected.getDate()).padStart(2, '0')
  return `${y}-${m}-${dd}`
}
