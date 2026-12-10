/**
 * Money display helpers.
 *
 * Currency display, masking and exact integer-cent helpers. Client derivations
 * use integer cents; binary floats are reserved for chart/display coordinates.
 */

import { getActivePinia } from 'pinia'

import { usePrivacyStore } from '@/stores/privacy'

import { formatUsd, maskFormatted } from './moneyFormat'

export { formatUsd, maskFormatted } from './moneyFormat'

/**
 * Whether the privacy "hide amounts" mask is currently on. Reads the active
 * Pinia privacy store; returns `false` when no Pinia is active so pure-util
 * callers and tests never throw and stay unmasked by default.
 */
function maskActive(): boolean {
  const pinia = getActivePinia()
  if (!pinia) return false
  return usePrivacyStore().maskEnabled
}

/**
 * Format an amount as USD currency, e.g. `1234.5` -> `"$1,234.50"`. When the
 * privacy mask is enabled, the amount is shown at a fixed thousands magnitude
 * (e.g. `"$X,XXX.XX"`).
 */
export function formatMoney(value: number): string {
  const s = formatUsd(value)
  return maskActive() ? maskFormatted(s) : s
}

/**
 * Format an account's signed balance for display, regardless of account kind.
 */
export function formatBalance(value: string | null): string {
  return formatMoney(parseAmount(value ?? '0'))
}

/**
 * Parse a JSON-safe decimal string (as the backend sends amounts) into a
 * number for display only. Unparseable input degrades to `0`.
 */
export function parseAmount(value: string): number {
  const n = Number(value)
  return Number.isFinite(n) ? n : 0
}

/**
 * Whole cents of a positive decimal string with at most two places, or `null`
 * when the input is not one. Integer arithmetic, so two amounts compare exactly.
 */
export function centsOf(value: string): number | null {
  const match = /^(\d+)(?:\.(\d{1,2}))?$/.exec(value.trim())
  if (!match) return null
  const cents = Number(match[1]) * 100 + Number((match[2] ?? '').padEnd(2, '0'))
  return Number.isSafeInteger(cents) ? cents : null
}

/** Exact signed cents for client money derivations; reject malformed amounts. */
export function signedCentsOf(value: string): bigint {
  const text = value.trim()
  const negative = text.startsWith('-')
  const cents = centsOf(negative ? text.slice(1) : text)
  if (cents === null) throw new Error('Invalid money amount')
  return BigInt(cents) * (negative ? -1n : 1n)
}

/** Exact decimal string from integer cents, including totals beyond safe floats. */
export function decimalFromCents(cents: bigint): string {
  const magnitude = cents < 0n ? -cents : cents
  return `${cents < 0n ? '-' : ''}${magnitude / 100n}.${String(magnitude % 100n).padStart(2, '0')}`
}

/** Format exact integer cents with the shared currency and privacy conventions. */
export function formatCents(cents: bigint): string {
  const magnitude = cents < 0n ? -cents : cents
  const dollars = (magnitude / 100n).toLocaleString('en-US')
  const formatted = `${cents < 0n ? '-' : ''}$${dollars}.${String(magnitude % 100n).padStart(2, '0')}`
  return maskActive() ? maskFormatted(formatted) : formatted
}
