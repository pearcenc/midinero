import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'

// Proxy contract test for the styling layer: jsdom cannot evaluate CSS or
// computed styles (see AC.1/AC.7), so this asserts the *foundation* of the
// theme — the design tokens declared in :root and the single import point in
// main.ts. Real visual appearance is covered by manual browser review.
// Paths resolve from process.cwd() (the frontend root where vitest runs);
// import.meta.url is not a file URL under the jsdom environment.

const themeCss = readFileSync(join(process.cwd(), 'src/styles/theme.css'), 'utf8')
const mainTs = readFileSync(join(process.cwd(), 'src/main.ts'), 'utf8')

const REQUIRED_TOKENS = [
  // Palette — primary blue
  '--color-primary',
  '--color-primary-strong',
  '--color-primary-tint',
  // Palette — accent orange
  '--color-accent',
  '--color-accent-strong',
  '--color-accent-tint',
  // Palette — neutrals
  '--color-bg',
  '--color-surface',
  '--color-row-alt',
  '--color-border',
  '--color-text',
  '--color-text-muted',
  // Palette — semantic
  '--color-danger',
  '--color-danger-tint',
  // Palette — row selection
  '--color-row-selected',
  '--color-on-selected',
  // Radii / spacing / elevation / typography / focus
  '--radius-sm',
  '--radius-md',
  '--radius-lg',
  '--space-1',
  '--space-2',
  '--space-3',
  '--space-4',
  '--space-5',
  '--space-6',
  '--shadow-1',
  '--shadow-2',
  '--font-sans',
  '--font-mono',
  '--focus-ring',
]

describe('theme.css design-token contract', () => {
  it('declares every required token inside :root', () => {
    const rootBlock = themeCss.match(/:root\s*\{([\s\S]*?)\}/)?.[1] ?? ''
    for (const token of REQUIRED_TOKENS) {
      expect(rootBlock, `missing token ${token}`).toContain(`${token}:`)
    }
  })

  it('uses the light-blue-and-white base with orange-accent sentinel values', () => {
    const min = themeCss.replace(/\s+/g, ' ')
    expect(min).toContain('--color-primary: #2563eb;')
    expect(min).toContain('--color-accent: #f97316;')
    expect(min).toContain('--color-row-alt: #f0f6fc;')
    expect(min).toContain('--color-bg: #ffffff;')
  })

  it('is imported (once) from main.ts', () => {
    const matches = mainTs.match(/import\s+['"]@\/styles\/theme\.css['"]/g) ?? []
    expect(matches.length).toBe(1)
  })
})
