/**
 * The money formatting and masking rules, free of any store.
 *
 * `money.ts` adds the privacy store on top; the report runtime bundles this
 * module so a report masks amounts exactly as the app does (#0369).
 */

const usd = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
})

/**
 * Mask an already-formatted currency string at a fixed thousands magnitude.
 * The sign, currency symbol, and presence of cents remain visible, but the
 * original order of magnitude does not (e.g. `"-$250.13"` becomes
 * `"-$X,XXX.XX"`). Pure and unit-testable.
 */
export function maskFormatted(formatted: string): string {
  return formatted.replace(/\d[\d,]*/, 'X,XXX').replace(/\d/g, 'X')
}

/**
 * Format an amount as USD currency to exactly two decimals, e.g. `1234.5` ->
 * `"$1,234.50"`, ignoring the privacy mask. The app's one money-display
 * convention: callers that resolve masking themselves (a chart told whether it
 * is masked, rather than reading the store) format through this (#0237).
 */
export function formatUsd(value: number): string {
  return usd.format(Number.isFinite(value) ? value : 0)
}
