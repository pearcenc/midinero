/**
 * Builds and serves the report runtime at /report-runtime/ (#0369).
 *
 * The runtime is the set of pre-allowed files a report frame may load:
 * `bridge.js` (src/report-runtime/bridge.ts as a classic IIFE), `report.css`
 * (with the app's theme tokens filled in) and `echarts.min.js`, copied from the
 * locked `echarts` package. `manifest.json` lists each with its kind, version
 * and sha256; its source is src/report-runtime/manifest.json, which the backend
 * also reads when no build is mounted.
 *
 * `vite dev` serves the files from memory with the headers the static mount
 * sends in production (`app/spa.py`); `vite build` emits them into
 * dist/report-runtime/.
 */
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import type { IncomingMessage, ServerResponse } from 'node:http'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'

import { build, type Plugin, type Rollup } from 'vite'

const ROOT = fileURLToPath(new URL('.', import.meta.url))
const PREFIX = '/report-runtime/'
const SOURCE_MANIFEST = `${ROOT}src/report-runtime/manifest.json`
const TYPES: Record<string, string> = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
}

type ManifestEntry = {
  path: string
  kind: 'script' | 'stylesheet' | 'image' | 'font'
  source: string
  description: string
  library?: string
  provides?: string
  version?: string
  sha256?: string
}

type RuntimeFile = { body: string; type: string; etag: string }

function sha256(body: string): string {
  return createHash('sha256').update(body).digest('hex')
}

async function buildBridge(entry: string): Promise<string> {
  const result = await build({
    configFile: false,
    logLevel: 'silent',
    resolve: { alias: { '@': `${ROOT}src` } },
    build: {
      write: false,
      emptyOutDir: false,
      copyPublicDir: false,
      minify: true,
      target: 'es2022',
      lib: { entry: `${ROOT}${entry}`, formats: ['iife'], name: 'mnBridge' },
    },
  })
  const outputs = (Array.isArray(result) ? result : [result]) as Rollup.RollupOutput[]
  const chunk = outputs[0].output.find((item) => item.type === 'chunk')
  if (!chunk || chunk.type !== 'chunk')
    throw new Error('report runtime: no bridge chunk')
  return chunk.code
}

function reportCss(entry: string): string {
  const theme = readFileSync(`${ROOT}src/styles/theme.css`, 'utf8')
  const tokens = /:root\s*\{[\s\S]*?\n\}/.exec(theme)
  if (!tokens) throw new Error('report runtime: no :root block in theme.css')
  return readFileSync(`${ROOT}${entry}`, 'utf8').replace('/* @tokens */', tokens[0])
}

function packageVersion(name: string): string {
  const require = createRequire(import.meta.url)
  const pkg = JSON.parse(
    readFileSync(require.resolve(`${name}/package.json`), 'utf8'),
  ) as {
    version: string
  }
  return pkg.version
}

/** Every runtime file keyed by its name under /report-runtime/. */
export async function buildRuntime(): Promise<Map<string, RuntimeFile>> {
  const manifest = JSON.parse(readFileSync(SOURCE_MANIFEST, 'utf8')) as {
    version: number
    files: ManifestEntry[]
  }
  const require = createRequire(import.meta.url)
  const appVersion = (
    JSON.parse(readFileSync(`${ROOT}package.json`, 'utf8')) as { version: string }
  ).version
  const files = new Map<string, RuntimeFile>()
  const entries: ManifestEntry[] = []
  for (const entry of manifest.files) {
    const name = entry.path.slice(PREFIX.length)
    let body: string
    let version = appVersion
    if (entry.source.endsWith('.ts')) {
      body = await buildBridge(entry.source)
    } else if (entry.source.startsWith('src/')) {
      body =
        entry.kind === 'stylesheet'
          ? reportCss(entry.source)
          : readFileSync(`${ROOT}${entry.source}`, 'utf8')
    } else {
      body = readFileSync(require.resolve(entry.source), 'utf8')
      version = packageVersion(entry.source.split('/')[0])
    }
    const digest = sha256(body)
    const extension = name.slice(name.lastIndexOf('.'))
    files.set(name, {
      body,
      type: TYPES[extension] ?? 'application/octet-stream',
      etag: `"${digest}"`,
    })
    entries.push({ ...entry, version, sha256: digest })
  }
  const built =
    JSON.stringify({ version: manifest.version, files: entries }, null, 2) + '\n'
  files.set('manifest.json', {
    body: built,
    type: TYPES['.json'],
    etag: `"${sha256(built)}"`,
  })
  return files
}

/** The headers every runtime response carries, in dev and behind app/spa.py. */
export const RUNTIME_HEADERS: Record<string, string> = {
  'Access-Control-Allow-Origin': '*',
  'X-Content-Type-Options': 'nosniff',
  'Cache-Control': 'no-cache',
}

export function reportRuntime(): Plugin {
  let cached: Promise<Map<string, RuntimeFile>> | null = null
  const files = () => (cached ??= buildRuntime())
  return {
    name: 'midinero-report-runtime',
    configureServer(server) {
      server.watcher.on('change', (path) => {
        if (
          path.includes('/src/report-runtime/') ||
          path.includes('/src/styles/') ||
          path.includes('/src/utils/')
        ) {
          cached = null
        }
      })
      server.middlewares.use(
        PREFIX,
        (req: IncomingMessage, res: ServerResponse, next: () => void) => {
          const name = (req.url ?? '').split('?')[0].replace(/^\//, '')
          files()
            .then((all) => {
              const file = all.get(name)
              if (!file) {
                res.statusCode = 404
                res.setHeader('X-Content-Type-Options', 'nosniff')
                res.end('not found')
                return
              }
              for (const [key, value] of Object.entries(RUNTIME_HEADERS))
                res.setHeader(key, value)
              res.setHeader('Content-Type', file.type)
              res.setHeader('ETag', file.etag)
              if (req.headers['if-none-match'] === file.etag) {
                res.statusCode = 304
                res.end()
                return
              }
              res.end(file.body)
            })
            .catch(next)
        },
      )
    },
    async generateBundle() {
      for (const [name, file] of await buildRuntime()) {
        this.emitFile({
          type: 'asset',
          fileName: `report-runtime/${name}`,
          source: file.body,
        })
      }
    },
  }
}
