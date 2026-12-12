/**
 * Assemble the application bundle (story #0314): `make desktop`.
 *
 * `@electron/packager` creates the relocatable directory. The Windows
 * installer wraps that verified directory separately (#0352).
 *
 * The payload (#0313) is carried as **extra resources**, one entry per
 * top-level directory, so it lands in Electron's resources directory as
 * `runtime`, `jre`, `backend`, `frontend`, `decoder` — exactly the paths
 * `src/backend.js` resolves for a packaged launch. Copying `payload/` whole
 * would nest everything one level deeper and break that silently.
 *
 * Bundles are built for the host architecture. The macOS release workflow
 * passes a temporary keychain to enable distribution signing.
 */

import { execFileSync } from 'node:child_process'
import {
  copyFileSync,
  existsSync,
  readdirSync,
  readFileSync,
  readlinkSync,
  statSync,
  symlinkSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs'
import { parseArgs } from 'node:util'
import { dirname, isAbsolute, join, relative, resolve, sep } from 'node:path'

import { packager } from '@electron/packager'

const HERE = import.meta.dirname
const PAYLOAD = join(HERE, 'payload')
const OUT = join(HERE, 'dist')
const { values } = parseArgs({
  options: { 'app-version': { type: 'string' }, 'sign-keychain': { type: 'string' } },
})
const signKeychain = values['sign-keychain']
if (signKeychain && process.platform !== 'darwin') {
  throw new Error('--sign-keychain requires macOS')
}
const version =
  values['app-version'] ??
  JSON.parse(readFileSync(join(HERE, 'package.json'), 'utf8')).version
if (typeof version !== 'string' || !/^\d+\.\d+\.\d+$/.test(version)) {
  throw new Error('Application version must contain three numeric components')
}

/** The app's own files. Everything else in `desktop/` is tooling or output. */
const KEEP = new Set(['package.json', 'src'])

if (!existsSync(join(PAYLOAD, 'payload.json'))) {
  console.error(`no runtime payload at ${PAYLOAD}; run \`make payload\``)
  process.exit(1)
}

// One entry per top-level name, so the bundle's Resources are the payload's
// own layout rather than a directory containing it.
const extraResource = readdirSync(PAYLOAD).map((name) => join(PAYLOAD, name))

const [app] = await packager({
  dir: HERE,
  out: OUT,
  name: 'midinero',
  appVersion: version,
  overwrite: true,
  // Only the main process ships. The renderer is served over HTTP by the
  // backend, so there is nothing else in `app/` to carry.
  ignore: (path) => path !== '' && !KEEP.has(path.replaceAll('\\', '/').split('/')[1]),
  prune: true,
  extraResource,
  appBundleId: 'org.midinero.desktop',
  afterCopyExtraResources: [preparePayload],
  osxSign: signKeychain
    ? {
        keychain: signKeychain,
        continueOnError: false,
        preAutoEntitlements: false,
        preEmbedProvisioningProfile: false,
        // The signer also discovers binary data, including JARs and fonts.
        ignore: (path) =>
          !statSync(path).isDirectory() &&
          !execFileSync('/usr/bin/file', ['-b', path], { encoding: 'utf8' }).startsWith(
            'Mach-O',
          ),
      }
    : false,
})

/**
 * Point the payload's symlinks back inside the bundle.
 *
 * Packager copies extra resources with `fs.cp`, which rewrites a relative link
 * (`runtime/bin/python3 -> python3.14`) as an absolute path into `payload/` on
 * the build machine. The bundle then runs here and nowhere else (#0422).
 */
function relinkPayload(resources) {
  for (const entry of readdirSync(resources, {
    recursive: true,
    withFileTypes: true,
  })) {
    if (!entry.isSymbolicLink()) continue
    const link = join(entry.parentPath, entry.name)
    const target = readlinkSync(link)
    if (!isAbsolute(target) || !target.startsWith(PAYLOAD + sep)) continue
    unlinkSync(link)
    symlinkSync(
      relative(dirname(link), join(resources, relative(PAYLOAD, target))),
      link,
    )
  }
}

/** Refuse a bundle with any link that leaves it: it would not run elsewhere. */
function requireSelfContained(root) {
  for (const entry of readdirSync(root, { recursive: true, withFileTypes: true })) {
    if (!entry.isSymbolicLink()) continue
    const link = join(entry.parentPath, entry.name)
    const target = resolve(dirname(link), readlinkSync(link))
    if (!target.startsWith(root + sep)) {
      throw new Error(`${link} points outside the bundle, to ${target}`)
    }
  }
}

/** @param {import('@electron/packager').HookFunctionArgs} options */
function preparePayload({ buildPath, platform }) {
  const resources =
    platform === 'darwin'
      ? join(buildPath, 'midinero.app', 'Contents', 'Resources')
      : join(buildPath, 'resources')
  relinkPayload(resources)

  // Make the macOS app self-contained before Packager seals it.
  if (platform === 'darwin') {
    for (const name of ['LICENSE', 'LICENSES.chromium.html']) {
      copyFileSync(
        join(buildPath, name),
        join(resources, 'licenses', `electron-${name}`),
      )
    }
  }
  requireSelfContained(buildPath)
}

writeFileSync(
  join(app, 'bundle.json'),
  JSON.stringify(
    {
      schema_version: 1,
      app_version: version,
      platform: process.platform,
      arch: process.arch,
    },
    null,
    2,
  ) + '\n',
)
console.log(`bundle: ${app}`)
