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
          return (
            data[at] === rgb[0] && data[at + 1] === rgb[1] && data[at + 2] === rgb[2]
          )
        }
        const scale = c.width / c.clientWidth
        const step = Math.ceil(4 * scale)
        for (let y = 0; y + step < height; y += 1) {
          for (let x = 0; x + 2 * step < width; x += 1) {
            if (
              solid(x, y) &&
              solid(x + step, y + step) &&
              solid(x + 2 * step, y + step)
            ) {
              return { x: (x + 2 * step) / scale, y: (y + step) / scale }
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
