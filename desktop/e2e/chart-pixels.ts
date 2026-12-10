import { expect, type Locator } from '@playwright/test'

export async function pointOfColor(canvas: Locator, hex: string) {
  const [r, g, b] = [1, 3, 5].map((at) => parseInt(hex.slice(at, at + 2), 16))
  const find = () =>
    canvas.evaluate(
      (el, rgb) => {
        const c = el as HTMLCanvasElement
        const ctx = c.getContext('2d')
        if (!ctx) return null
        const { data, width, height } = ctx.getImageData(0, 0, c.width, c.height)
        const solid = (x: number, y: number) => {
          const at = (y * width + x) * 4
          // Rasterization can vary slightly across graphics stacks.
          return (
            data[at + 3] === 255 &&
            rgb.every((channel, i) => Math.abs(data[at + i] - channel) <= 6)
          )
        }
        const scale = c.width / c.clientWidth
        // A small value can have a narrow bar even though it is still tall.
        const step = Math.ceil(3 * scale)
        const filled = (x: number, y: number) => solid(x, y) && solid(x + 1, y)
        for (let y = 0; y + 2 * step < height; y += 1) {
          for (let x = 0; x + 1 < width; x += 1) {
            if (filled(x, y) && filled(x, y + step) && filled(x, y + 2 * step)) {
              return { x: (x + 1) / scale, y: (y + step + 0.5) / scale }
            }
          }
        }
        return null
      },
      [r, g, b],
    )
  let point: { x: number; y: number } | null = null
  await expect
    .poll(async () => (point = await find()), { message: `no ${hex} bar drawn` })
    .not.toBeNull()
  return point!
}
