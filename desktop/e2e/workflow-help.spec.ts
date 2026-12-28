/// <reference lib="dom" />
import { desktopRequest } from './local-api'
import { _electron as electron, expect, test } from '@playwright/test'

const BUNDLE = process.env.MIDINERO_BUNDLE ?? ''
test.skip(!BUNDLE, 'requires the copied package')

test('packaged workflow help dismissal survives a new port and remains available on demand', async () => {
  const launch = () =>
    electron.launch({
      executablePath: BUNDLE,
      env: { ...(process.env as Record<string, string>), MIDINERO_TEST_MODE: '1' },
    })
  let app = await launch()
  try {
    let page = await app.firstWindow({ timeout: 120000 })
    await page.waitForLoadState('domcontentloaded')
    const origin = new URL(page.url()).origin
    const before = await (
      await desktopRequest(page, 'GET', `${origin}/api/accounts`)
    ).json()
    await page.goto(`${origin}/bills`)
    await expect(page.getByTestId('help-dialog-bills')).toBeVisible()
    await page.getByTestId('help-dismiss-bills').click()
    await expect(page.getByTestId('help-dialog-bills')).not.toBeVisible()
    await page.goto(`${origin}/forecast`)
    await expect(page.getByTestId('help-dialog-forecast')).toBeVisible()
    await page.getByTestId('help-close-forecast').click()
    await app.close()
    app = await launch()
    page = await app.firstWindow({ timeout: 120000 })
    await page.waitForLoadState('domcontentloaded')
    const restartedOrigin = new URL(page.url()).origin
    expect(restartedOrigin).not.toBe(origin)
    await page.goto(`${restartedOrigin}/bills`)
    await expect(page.getByTestId('help-bills')).toHaveAttribute(
      'data-help-ready',
      'true',
    )
    await expect(page.getByTestId('help-dialog-bills')).not.toBeVisible()
    await page.bringToFront()
    await expect.poll(() => page.evaluate(() => document.hasFocus())).toBe(true)
    await page.getByTestId('help-bills').press('Enter')
    await expect(page.getByTestId('help-dialog-bills')).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(page.getByTestId('help-bills')).toBeFocused()
    await page.goto(`${restartedOrigin}/forecast`)
    await expect(page.getByTestId('help-dialog-forecast')).toBeVisible()
    await page.getByTestId('help-dismiss-forecast').click()
    expect(
      await (
        await desktopRequest(page, 'GET', `${restartedOrigin}/api/accounts`)
      ).json(),
    ).toEqual(before)
    expect(
      (
        await (
          await desktopRequest(page, 'GET', `${restartedOrigin}/api/settings/help`)
        ).json()
      ).dismissed,
    ).toEqual(['bills', 'forecast'])
  } finally {
    await app.close()
  }
})
