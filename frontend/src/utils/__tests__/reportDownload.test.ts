import { describe, expect, it } from 'vitest'
import { buildDownload, downloadName } from '../reportDownload'

const runtime = new Map([
  ['/report-runtime/bridge.js', 'window.bridgeReady=true;'],
  ['/report-runtime/report.css', 'body{color:black}'],
  ['/report-runtime/chart.js', 'window.chartReady=true;'],
])

describe('offline report boundary', () => {
  it('keeps report markup inside an opaque document and inlines its dependencies', () => {
    const html = buildDownload(
      '<html><head><script src="/report-runtime/chart.js"></script></head><body><h1>Financial summary</h1><script>window.secretData=123;</script></body></html>',
      runtime,
      true,
    )
    const outer = new DOMParser().parseFromString(html, 'text/html')
    expect(outer.querySelector('h1')).toBeNull()
    expect(outer.querySelectorAll('iframe')).toHaveLength(1)
    const frame = outer.querySelector('iframe')!
    expect(frame.getAttribute('sandbox')).toBe('allow-scripts allow-modals')
    const csp = outer.querySelector('meta[http-equiv]')!.getAttribute('content')!
    expect(csp).toContain("frame-src 'none'")
    expect(csp).toContain("connect-src 'none'")
    const inner = new DOMParser().parseFromString(
      frame.getAttribute('srcdoc')!,
      'text/html',
    )
    expect(inner.querySelector('h1')!.textContent).toBe('Financial summary')
    expect(inner.querySelector('[src],link')).toBeNull()
    expect(inner.head.textContent).toContain('"mask":true')
    expect(inner.head.textContent).toContain('window.chartReady=true;')
    expect(outer.body.textContent).not.toContain('window.secretData')
  })

  it('does not let a runtime string terminate its script or escape srcdoc', () => {
    const hostile = new Map(runtime)
    hostile.set(
      '/report-runtime/bridge.js',
      'const x="</script><img id=escaped src=https://example.invalid>";',
    )
    const outer = new DOMParser().parseFromString(
      buildDownload('<html><head></head><body></body></html>', hostile, false),
      'text/html',
    )
    expect(outer.querySelector('#escaped')).toBeNull()
    const inner = new DOMParser().parseFromString(
      outer.querySelector('iframe')!.getAttribute('srcdoc')!,
      'text/html',
    )
    expect(inner.querySelector('#escaped')).toBeNull()
    expect(inner.head.textContent).toContain('<\\/script>')
  })

  it('refuses an incomplete export instead of retaining a network dependency', () => {
    expect(() => buildDownload('<p>Report</p>', new Map(), false)).toThrow('incomplete')
    expect(() =>
      buildDownload(
        '<script src="https://example.invalid/x.js"></script>',
        runtime,
        false,
      ),
    ).toThrow('unavailable offline')
    expect(() =>
      buildDownload('<link rel="stylesheet" href="/missing.css">', runtime, false),
    ).toThrow('unavailable offline')
  })

  it('generates bounded local filenames', () => {
    expect(downloadName('../../My Report', 3)).toBe('my-report-r3.html')
    expect(downloadName(null, 1)).toBe('report-r1.html')
    expect(downloadName('???', 1)).toBe('report-r1.html')
    expect(downloadName('a'.repeat(100), 1).length).toBe(68)
  })
})
