/**
 * Where the backend is, and how it is started (story #0312).
 *
 * Two layouts, one shape. In development the shell runs the checkout's own
 * virtualenv; in a bundle it runs the runtime payload #0313 assembles beside
 * it. Both are resolved here rather than at the call site so the difference is
 * one function with two branches instead of an `if` inside the launch path.
 *
 * **The interpreter is named directly, never `uv run`.** `uv` would be the
 * parent of the Python process, which makes the thing holding the SQLite file a
 * *grandchild* of the shell — and a grandchild is exactly what survives a kill
 * aimed at the child, holds the file and its WAL, and makes the next launch
 * contend with a process the user cannot see.
 */

import { join } from 'node:path'

/** The module the app is served with: it binds what `app/bind.py` validated. */
const SERVE_MODULE = 'app.serve'

/** Migrations run before the app, which is where first-run setup lives (#0311). */
const MIGRATE_MODULE = 'app.migrate'

/**
 * The two commands the shell runs, in order, and where the SPA is served from.
 *
 * @param {{ packaged: boolean, repoRoot: string, resourcesPath: string, platform?: NodeJS.Platform }} options
 */
export function backendLayout({
  packaged,
  repoRoot,
  resourcesPath,
  platform = process.platform,
}) {
  const root = packaged ? resourcesPath : repoRoot
  const backendDir = packaged ? join(root, 'backend') : join(repoRoot, 'backend')
  const windows = platform === 'win32'
  const python = packaged
    ? join(root, 'runtime', ...(windows ? ['python.exe'] : ['bin', 'python3']))
    : join(
        repoRoot,
        'backend',
        '.venv',
        ...(windows ? ['Scripts', 'python.exe'] : ['bin', 'python']),
      )
  const staticDir = packaged
    ? join(root, 'frontend')
    : join(repoRoot, 'frontend', 'dist')
  return {
    python,
    cwd: backendDir,
    staticDir,
    // A bundle carries its own JRE and its own prebuilt decoder (#0313). Both
    // are inside the bundle and therefore on nobody's PATH, so they are handed
    // to the child rather than looked up; in a checkout they are null and the
    // backend keeps the behaviour it has always had — `java` from PATH, and the
    // artifacts under `backend/`.
    java: packaged ? join(root, 'jre', 'bin', windows ? 'java.exe' : 'java') : null,
    decoderDir: packaged ? join(root, 'decoder') : null,
    codexCli: packaged ? join(root, 'codex', windows ? 'codex.exe' : 'codex') : null,
    migrateArgs: ['-m', MIGRATE_MODULE],
    serveArgs: ['-m', SERVE_MODULE],
  }
}

/**
 * Why a missing piece of the layout is worth its own message.
 *
 * In development the two ways to arrive here are a checkout that has never run
 * `uv sync` and one that has never built the frontend. Both produce a window
 * that loads nothing, and neither says so.
 *
 * @param {{ python: string, staticDir: string, codexCli?: string | null }} layout
 * @param {(path: string) => boolean} exists
 * @returns {string | null}
 */
export function missingPiece({ python, staticDir, codexCli }, exists) {
  if (!exists(python)) {
    return `No Python interpreter at ${python}. Run \`make backend-install\`.`
  }
  if (!exists(staticDir)) {
    return `No built frontend at ${staticDir}. Run \`make desktop-build\`.`
  }
  if (codexCli && !exists(codexCli)) {
    return `No bundled Codex CLI at ${codexCli}. Run \`make payload\`.`
  }
  return null
}
