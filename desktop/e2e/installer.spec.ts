/// <reference lib="dom" />
import { desktopRequest } from './local-api'
/** Actual per-user install, upgrade and uninstall on an isolated Windows path. */
import { spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, readFileSync } from 'node:fs'
import { basename, join, resolve } from 'node:path'
import { _electron as electron, expect, test } from '@playwright/test'

const workspace = process.env.MIDINERO_INSTALLER_WORKSPACE ?? ''
const first = process.env.MIDINERO_INSTALLER_FIRST ?? ''
const upgrade = process.env.MIDINERO_INSTALLER_UPGRADE ?? ''
const firstVersion = process.env.MIDINERO_INSTALLER_FIRST_VERSION ?? ''
const upgradeVersion = process.env.MIDINERO_INSTALLER_UPGRADE_VERSION ?? ''
test.skip(
  process.platform !== 'win32' || !workspace || !first || !upgrade,
  'run the Windows installer-check script',
)

function setup(executable: string, args: string[]): void {
  const result = spawnSync(
    executable,
    ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', ...args],
    { timeout: 180000, stdio: 'inherit' },
  )
  if (result.error) throw result.error
  expect(result.status).toBe(0)
}

test('installation, upgrade and uninstall preserve the isolated SQLite data', async () => {
  test.setTimeout(600000)
  expect(basename(workspace)).toMatch(/^midinero-installer-test-/)
  for (const artifact of [first, upgrade]) {
    expect(JSON.parse(readFileSync(`${artifact}.json`, 'utf8')).test_install).toBe(true)
  }
  const install = join(workspace, 'program'),
    data = join(workspace, 'data')
  const database = join(data, 'installer.test.db')
  expect(resolve(database)).toMatch(/\.test\.db$/)
  expect(existsSync(database)).toBe(false)
  mkdirSync(data, { recursive: true })
  const environment: Record<string, string> = {
    ...(process.env as Record<string, string>),
    PATH: `${process.env.SystemRoot}\\System32;${process.env.SystemRoot}`,
    MIDINERO_APP_DIR: data,
    MIDINERO_DATABASE_URL: `sqlite+aiosqlite:///${database.replaceAll('\\', '/')}`,
    MIDINERO_SETTINGS_FILE: join(data, 'settings.test.json'),
    MIDINERO_TEST_MODE: '1',
  }
  for (const name of ['PYTHONPATH', 'PYTHONHOME', 'JAVA_HOME', 'NODE_PATH']) {
    delete environment[name]
  }
  const launch = (version: string) =>
    electron.launch({
      executablePath: join(install, `app-${version}`, 'midinero.exe'),
      env: environment,
    })
  const uninstaller = join(install, 'uninstall', 'unins000.exe')
  let uninstalled = false
  let accountId = 0
  try {
    setup(first, [`/DIR=${install}`, `/LOG=${join(workspace, 'install.log')}`])
    expect(existsSync(uninstaller)).toBe(true)
    let app = await launch(firstVersion)
    try {
      expect(await app.evaluate(({ app }) => app.getVersion())).toBe(firstVersion)
      const page = await app.firstWindow({ timeout: 120000 })
      await page.waitForLoadState('domcontentloaded')
      const origin = new URL(page.url()).origin
      const account = await desktopRequest(page, 'POST', `${origin}/api/accounts`, {
        data: {
          name: 'Synthetic installer account',
          kind: 'checking',
          opening_balance: '123.45',
        },
      })
      expect(account.ok()).toBe(true)
      accountId = (await account.json()).id
      expect(
        (
          await desktopRequest(page, 'PATCH', `${origin}/api/settings/application`, {
            data: { local_timezone: 'Pacific/Auckland' },
          })
        ).ok(),
      ).toBe(true)
    } finally {
      await app.close()
    }
    expect(existsSync(database)).toBe(true)
    setup(upgrade, [`/DIR=${install}`, `/LOG=${join(workspace, 'upgrade.log')}`])
    app = await launch(upgradeVersion)
    try {
      expect(await app.evaluate(({ app }) => app.getVersion())).toBe(upgradeVersion)
      const page = await app.firstWindow({ timeout: 120000 })
      await page.waitForLoadState('domcontentloaded')
      const origin = new URL(page.url()).origin
      const accounts = await (
        await desktopRequest(page, 'GET', `${origin}/api/accounts`)
      ).json()
      expect(accounts).toEqual(
        expect.arrayContaining([
          expect.objectContaining({
            id: accountId,
            name: 'Synthetic installer account',
            opening_balance: '123.45',
          }),
        ]),
      )
      const settings = await (
        await desktopRequest(page, 'GET', `${origin}/api/settings/application`)
      ).json()
      expect(
        settings.settings.find((s: { name: string }) => s.name === 'local_timezone')
          .value,
      ).toBe('Pacific/Auckland')
    } finally {
      await app.close()
    }
    const before = readFileSync(database)
    setup(uninstaller, [`/LOG=${join(workspace, 'uninstall.log')}`])
    uninstalled = true
    await expect
      .poll(() => existsSync(join(install, `app-${upgradeVersion}`, 'midinero.exe')))
      .toBe(false)
    expect(existsSync(join(install, `app-${firstVersion}`, 'midinero.exe'))).toBe(false)
    expect(readFileSync(database)).toEqual(before)
  } finally {
    if (!uninstalled && existsSync(uninstaller)) setup(uninstaller, [])
  }
})
