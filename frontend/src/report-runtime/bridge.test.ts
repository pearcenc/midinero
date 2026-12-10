import { beforeAll, describe, expect, it, vi } from 'vitest'

type Mn = {
  usd: (v: unknown) => string
  fmt: {
    usd: (v: unknown) => string
    pct: (v: unknown) => string
    month: (v: unknown) => string
  }
  data: (id: string) => unknown
  fillAmounts: (root?: ParentNode) => void
  chart: (target: unknown, option: Record<string, unknown>) => unknown
}

const mn = () => (window as unknown as { mn: Mn }).mn

describe('report bridge', () => {
  beforeAll(async () => {
    window.location.hash = '#mn=chan&mask=0'
    await import('@/report-runtime/bridge')
  })

  it('formats amounts, percentages and months', () => {
    expect(mn().usd(1234.5)).toBe('$1,234.50')
    expect(mn().usd('x')).toBe('$0.00')
    expect(mn().fmt.usd({ value: [1, -2] })).toBe('-$2.00')
    expect(mn().fmt.usd(3)).toBe('$3.00')
    expect(mn().fmt.pct(0.256)).toBe('25.6%')
    expect(mn().fmt.month('2026-03-15')).toBe('Mar 2026')
    expect(mn().fmt.month('later')).toBe('later')
  })

  it('reads embedded data and fills data-usd elements', () => {
    document.body.innerHTML =
      '<script type="application/json" id="d">{"a": [1]}</script><span data-usd="9"></span>'
    expect(mn().data('d')).toEqual({ a: [1] })
    expect(() => mn().data('missing')).toThrow('no element has id "missing"')
    mn().fillAmounts()
    expect(document.querySelector('span')?.textContent).toBe('$9.00')
  })

  it('refuses a chart without a container or without echarts', () => {
    expect(() => mn().chart('#nowhere', {})).toThrow('no element matches')
    document.body.innerHTML = '<div id="c"></div>'
    expect(() => mn().chart('#c', {})).toThrow('echarts is not loaded')
  })

  it('stubs the dialogs a report may not open', () => {
    const original = console.warn
    console.warn = vi.fn()
    expect(window.confirm('x')).toBe(false)
    expect(window.prompt('x')).toBeNull()
    expect(window.alert('x')).toBeUndefined()
    console.warn = original
  })

  it('keeps mn immutable', () => {
    expect(Object.isFrozen(mn())).toBe(true)
  })
})
