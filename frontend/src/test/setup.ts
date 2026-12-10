import { createPinia, setActivePinia } from 'pinia'
import { beforeEach } from 'vitest'

// Test setup: jsdom lacks a few browser APIs that vue-echarts / ECharts rely
// on. Provide minimal stubs so chart components can mount and render in unit
// tests without noisy "not implemented" errors.

const noop = () => undefined

const fakeContext = {
  measureText: (text: string) => ({ width: String(text).length * 8 }),
  createLinearGradient: () => ({ addColorStop: noop }),
  getImageData: () => ({ data: [] as number[] }),
  // Canvas 2D methods ECharts' measurement path may touch:
  scale: noop,
  translate: noop,
  clearRect: noop,
  fillRect: noop,
  save: noop,
  restore: noop,
  beginPath: noop,
  moveTo: noop,
  lineTo: noop,
  stroke: noop,
  fill: noop,
  setTransform: noop,
  arc: noop,
  closePath: noop,
  drawImage: noop,
  setLineDash: noop,
  fillText: noop,
  strokeText: noop,
  rect: noop,
}

class ResizeObserverStub {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

// jsdom's getContext exists but throws unless the optional 'canvas' package is
// installed; replace it with a no-op 2D context so ECharts can measure text.
Object.defineProperty(HTMLCanvasElement.prototype, 'getContext', {
  configurable: true,
  value: () => fakeContext as unknown as CanvasRenderingContext2D,
})

// Node 22 (used to run tests) ships an experimental `localStorage` global that
// is present but bound to an unusable `undefined` unless `--localstorage-file`
// is provided, so the bare `localStorage` global (and with it jsdom's window
// Storage) is unavailable in tests. Provide a minimal in-memory shim (installed
// only when the global is undefined) so the privacy store — and any future
// localStorage use — can be read/written deterministically. The app shims
// persistence with try/catch, so this is a convenience, not a contract.
class LocalStorageShim {
  private readonly store = new Map<string, string>()

  get length(): number {
    return this.store.size
  }

  clear(): void {
    this.store.clear()
  }

  getItem(key: string): string | null {
    return this.store.has(key) ? this.store.get(key)! : null
  }

  setItem(key: string, value: string): void {
    this.store.set(key, String(value))
  }

  removeItem(key: string): void {
    this.store.delete(key)
  }

  key(index: number): string | null {
    return [...this.store.keys()][index] ?? null
  }
}

if (typeof globalThis.localStorage === 'undefined') {
  ;(globalThis as Record<string, unknown>).localStorage = new LocalStorageShim()
}

if (!('ResizeObserver' in globalThis)) {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  ;(globalThis as any).ResizeObserver = ResizeObserverStub
}

// Every component may consult a Pinia store — the identity store's `canWrite`
// gates write affordances app-wide (feature #0183) — so give each test a fresh,
// active Pinia. A test that wants its own still calls `setActivePinia`, which
// simply replaces this one; the per-test instance keeps store state from leaking
// between tests.
beforeEach(() => {
  setActivePinia(createPinia())
})
