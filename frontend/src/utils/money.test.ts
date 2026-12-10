import { afterEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import {
  centsOf,
  formatBalance,
  formatMoney,
  formatUsd,
  maskFormatted,
  parseAmount,
} from '@/utils/money'
import { usePrivacyStore } from '@/stores/privacy'

describe('formatUsd', () => {
  // The mask case below sets an active Pinia; clear it so it never leaks into
  // the unmasked cases that follow.
  afterEach(() => {
    setActivePinia(undefined)
  })

  it('formats to exactly two decimals, rounding a longer value', () => {
    expect(formatUsd(1234.5)).toBe('$1,234.50')
    expect(formatUsd(1977.9999999999998)).toBe('$1,978.00')
    expect(formatUsd(-250.125)).toBe('-$250.13')
  })

  it('degrades a non-finite value to zero rather than "$NaN"', () => {
    expect(formatUsd(Number.NaN)).toBe('$0.00')
    expect(formatUsd(Number.POSITIVE_INFINITY)).toBe('$0.00')
  })

  it('ignores the privacy mask (the caller resolves masking)', () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    usePrivacyStore().maskEnabled = true

    expect(formatUsd(1234.5)).toBe('$1,234.50')
  })
})

describe('formatMoney', () => {
  it('formats zero', () => {
    expect(formatMoney(0)).toBe('$0.00')
  })

  it('formats a positive value with cents', () => {
    expect(formatMoney(1234.5)).toBe('$1,234.50')
  })

  it('formats and rounds a negative value', () => {
    expect(formatMoney(-250.125)).toBe('-$250.13')
  })
})

describe('maskFormatted', () => {
  it('masks an amount at a single-thousands magnitude', () => {
    expect(maskFormatted('$1,234.50')).toBe('$X,XXX.XX')
  })

  it('preserves the sign without revealing a smaller magnitude', () => {
    expect(maskFormatted('-$250.13')).toBe('-$X,XXX.XX')
  })

  it('does not reveal zero', () => {
    expect(maskFormatted('$0.00')).toBe('$X,XXX.XX')
  })

  it('does not reveal a larger magnitude', () => {
    expect(maskFormatted('$12,345.67')).toBe('$X,XXX.XX')
  })
})

describe('formatMoney (mask enabled)', () => {
  // Each masked case sets its own active Pinia and clears it afterwards so the
  // guard in `formatMoney` never leaks into the unmasked passthrough cases.
  afterEach(() => {
    setActivePinia(undefined)
  })

  it('redacts digits when the privacy store mask is on', () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    usePrivacyStore().maskEnabled = true
    expect(formatMoney(1234.5)).toBe('$X,XXX.XX')
    expect(formatMoney(-250.13)).toBe('-$X,XXX.XX')
  })

  it('stays unmasked when the mask is off', () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    usePrivacyStore().maskEnabled = false
    expect(formatMoney(1234.5)).toBe('$1,234.50')
  })
})

describe('parseAmount', () => {
  it('parses a decimal string', () => {
    expect(parseAmount('1234.50')).toBe(1234.5)
  })

  it('parses negative amounts', () => {
    expect(parseAmount('-2.66')).toBe(-2.66)
  })

  it('degrades unparseable input to zero', () => {
    expect(parseAmount('nope')).toBe(0)
  })
})

describe('formatBalance', () => {
  afterEach(() => {
    setActivePinia(undefined)
  })

  it('shows a checking balance verbatim', () => {
    expect(formatBalance('6228.98')).toBe('$6,228.98')
  })

  it('shows a savings balance verbatim', () => {
    expect(formatBalance('-123.45')).toBe('-$123.45')
  })

  it('preserves a negative credit balance sign', () => {
    expect(formatBalance('-4111.64')).toBe('-$4,111.64')
  })

  it('shows a positive credit balance verbatim', () => {
    expect(formatBalance('50.00')).toBe('$50.00')
  })

  it('handles a null balance as zero', () => {
    expect(formatBalance(null)).toBe('$0.00')
  })

  it('preserves the sign while privacy masking is enabled', () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    usePrivacyStore().maskEnabled = true

    expect(formatBalance('-4111.64')).toBe('-$X,XXX.XX')
    expect(formatBalance('50.00')).toBe('$X,XXX.XX')
    expect(formatBalance(null)).toBe('$X,XXX.XX')
  })
})

describe('centsOf', () => {
  it('reads whole cents from up to two decimal places', () => {
    expect(centsOf('120')).toBe(12000)
    expect(centsOf('120.5')).toBe(12050)
    expect(centsOf(' 0.07 ')).toBe(7)
    expect(centsOf('120.00')).toBe(centsOf('120'))
  })

  it('rejects signs, extra places, and non-numbers', () => {
    expect(centsOf('-5')).toBeNull()
    expect(centsOf('1.005')).toBeNull()
    expect(centsOf('abc')).toBeNull()
    expect(centsOf('')).toBeNull()
    expect(centsOf('99999999999999999999')).toBeNull()
  })
})
