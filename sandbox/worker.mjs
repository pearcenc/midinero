/**
 * The Pyodide worker both sandbox hosts run (#0400).
 *
 * The same module Worker runs in Chromium (the Electron host, #0403) and in
 * Deno (#0401). The host decides what the worker can reach.
 *
 * Messages in:  {type:'init', interrupt}  then  {type:'run', id, files, ...}
 * Messages out: {type:'ready', versions}, {type:'output', ...}, {type:'result', ...}
 */

import { loadPyodide } from './vendor/pyodide/pyodide.mjs'

const WORKSPACE = '/workspace'
const INDEX = new URL('./vendor/pyodide/', import.meta.url)
// Under Deno, Pyodide reads its files through the Node file API, which wants a
// path; a browser fetches them by URL.
const INDEX_URL =
  'Deno' in globalThis ? (await import('node:url')).fileURLToPath(INDEX) : INDEX.href

// Python run once at start-up: the no-shell stubs and the job runner.
const BOOTSTRAP = String.raw`
import ast, builtins, inspect, json, os, runpy, shutil, sys, traceback, types

_NO_SHELL = (
    "There is no shell in this sandbox: {} is unavailable. Do the work in "
    "Python instead (open(), json, csv, decimal, pandas)."
)

class _NoShellError(RuntimeError):
    pass

class _NoShellModule(types.ModuleType):
    """Imports succeed so libraries load; using anything raises the message."""
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        if name[:1].isupper() and name.endswith(("Error", "Exception", "Expired")):
            return _NoShellError
        def blocked(*args, **kwargs):
            raise _NoShellError(_NO_SHELL.format(f"{self.__name__}.{name}"))
        return blocked

for _name in ("subprocess", "multiprocessing", "pty"):
    sys.modules[_name] = _NoShellModule(_name)

def _blocked(name):
    def blocked(*args, **kwargs):
        raise _NoShellError(_NO_SHELL.format(name))
    return blocked

for _name in (
    "system", "popen", "fork", "forkpty", "execv", "execve", "execl", "execle",
    "execlp", "execlpe", "execvp", "execvpe", "spawnl", "spawnle", "spawnlp",
    "spawnlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe", "posix_spawn",
    "posix_spawnp",
):
    setattr(os, _name, _blocked(f"os.{_name}"))

def _midinero_reset_workspace():
    os.makedirs("${WORKSPACE}", exist_ok=True)
    os.chdir("/")
    for entry in os.listdir("${WORKSPACE}"):
        path = os.path.join("${WORKSPACE}", entry)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.unlink(path)

def _midinero_list_workspace():
    found = []
    for root, _dirs, files in os.walk("${WORKSPACE}"):
        for name in files:
            found.append(os.path.relpath(os.path.join(root, name), "${WORKSPACE}"))
    return json.dumps(sorted(found))

def _midinero_print_exception(exc):
    # Drop the harness's own frame so the traceback starts at the job's code.
    tb = exc.__traceback__
    if tb is not None and tb.tb_frame.f_code.co_name == "_midinero_run":
        tb = tb.tb_next
    traceback.print_exception(type(exc), exc, tb)

async def _midinero_run(job_json):
    job = json.loads(job_json)
    os.chdir("${WORKSPACE}")
    # A module imported from the workspace by an earlier job must be re-read.
    for name, module in list(sys.modules.items()):
        if (getattr(module, "__file__", None) or "").startswith("${WORKSPACE}"):
            del sys.modules[name]
    sys.path[:] = [p for p in sys.path if not p.startswith("${WORKSPACE}")]
    exit_code = 0
    interrupted = False
    try:
        if job["script"] is not None:
            path = os.path.normpath(os.path.join("${WORKSPACE}", job["script"]))
            sys.path.insert(0, os.path.dirname(path))
            sys.argv = [job["script"], *job["args"]]
            runpy.run_path(path, run_name="__main__")
        else:
            sys.path.insert(0, "${WORKSPACE}")
            sys.argv = ["-c", *job["args"]]
            code = compile(
                job["code"], "<code>", "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT
            )
            result = eval(code, {"__name__": "__main__", "__builtins__": builtins})
            if inspect.iscoroutine(result):
                await result
    except SystemExit as exc:
        if exc.code is None:
            exit_code = 0
        elif isinstance(exc.code, int):
            exit_code = exc.code
        else:
            print(exc.code, file=sys.stderr)
            exit_code = 1
    except KeyboardInterrupt as exc:
        interrupted = True
        exit_code = 130
        _midinero_print_exception(exc)
    except BaseException as exc:
        exit_code = 1
        _midinero_print_exception(exc)
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os.chdir("/")
    return json.dumps({"exit_code": exit_code, "interrupted": interrupted})
`

/** Head-and-tail byte capture, the way Pyvisor caps a stream. */
class Capture {
  /** @param {string} stream @param {number} cap */
  constructor(stream, cap) {
    this.stream = stream
    this.half = Math.max(1, Math.floor(cap / 2))
    this.head = new Uint8Array(0)
    /** @type {Uint8Array[]} */
    this.tail = []
    this.tailBytes = 0
    this.total = 0
  }

  /** @param {Uint8Array} bytes */
  write(bytes) {
    this.total += bytes.length
    let rest = bytes
    if (this.head.length < this.half) {
      const take = rest.subarray(0, this.half - this.head.length)
      const head = new Uint8Array(this.head.length + take.length)
      head.set(this.head)
      head.set(take, this.head.length)
      this.head = head
      // Streamed to the host so a worker it has to terminate still has output.
      postMessage({ type: 'output', stream: this.stream, data: take.slice() })
      rest = rest.subarray(take.length)
    }
    if (rest.length) {
      this.tail.push(rest.slice())
      this.tailBytes += rest.length
      while (this.tail.length > 1 && this.tailBytes - this.tail[0].length >= this.half) {
        this.tailBytes -= this.tail.shift()?.length ?? 0
      }
    }
    return bytes.length
  }

  result() {
    const decoder = new TextDecoder('utf-8', { fatal: false })
    const tail = new Uint8Array(this.tailBytes)
    let offset = 0
    for (const chunk of this.tail) {
      tail.set(chunk, offset)
      offset += chunk.length
    }
    const keptTail = tail.subarray(Math.max(0, tail.length - this.half))
    const omitted = this.total - this.head.length - keptTail.length
    if (omitted <= 0) {
      return { text: decoder.decode(this.head) + decoder.decode(keptTail), truncated: false }
    }
    return {
      text:
        decoder.decode(this.head) +
        `\n…[${omitted} bytes omitted]…\n` +
        decoder.decode(keptTail),
      truncated: true,
    }
  }
}

/** @type {any} */
let pyodide = null

/** @param {Uint8Array} a @param {Uint8Array} b */
function sameBytes(a, b) {
  if (a.length !== b.length) return false
  for (let i = 0; i < a.length; i += 1) if (a[i] !== b[i]) return false
  return true
}

/** @param {{interrupt: SharedArrayBuffer | null}} message */
async function init(message) {
  pyodide = await loadPyodide({ indexURL: INDEX_URL, fullStdLib: false })
  if (message.interrupt) {
    pyodide.setInterruptBuffer(new Uint8Array(message.interrupt))
  }
  pyodide.runPython(BOOTSTRAP)
  const python = pyodide.runPython('import sys; sys.version.split()[0]')
  const packages = Object.keys(pyodide.loadedPackages)
  const lock = await (await fetch(new URL('pyodide-lock.json', INDEX))).json()
  postMessage({
    type: 'ready',
    versions: {
      pyodide: pyodide.version,
      python,
      packages: Object.fromEntries(
        Object.entries(lock.packages).map(([name, entry]) => [
          name,
          /** @type {{version: string}} */ (entry).version,
        ]),
      ),
      preloaded: packages,
    },
  })
}

/**
 * @param {{ id: number, files: Record<string, Uint8Array>, code: string | null,
 *   script: string | null, args: string[], outputCap: number }} job
 */
async function run(job) {
  const stdout = new Capture('stdout', job.outputCap)
  const stderr = new Capture('stderr', job.outputCap)
  pyodide.setStdout({ write: (/** @type {Uint8Array} */ b) => stdout.write(b) })
  pyodide.setStderr({ write: (/** @type {Uint8Array} */ b) => stderr.write(b) })
  let outcome = { exit_code: 1, interrupted: false }
  let status = 'completed'
  try {
    pyodide.globals.get('_midinero_reset_workspace')()
    for (const [path, bytes] of Object.entries(job.files)) {
      const target = `${WORKSPACE}/${path}`
      pyodide.FS.mkdirTree(target.slice(0, target.lastIndexOf('/')))
      pyodide.FS.writeFile(target, bytes)
    }
    // Only vendored packages resolve; the trimmed lock names nothing else.
    const sources = [job.code ?? '']
    for (const [path, bytes] of Object.entries(job.files)) {
      if (path.endsWith('.py')) sources.push(new TextDecoder().decode(bytes))
    }
    await pyodide.loadPackagesFromImports(sources.join('\n'), {
      messageCallback: () => {},
      errorCallback: () => {},
    })
    const run = pyodide.globals.get('_midinero_run')
    outcome = JSON.parse(
      await run(JSON.stringify({ code: job.code, script: job.script, args: job.args })),
    )
    run.destroy()
  } catch (error) {
    status = 'runtime_error'
    stderr.write(new TextEncoder().encode(`\n${String(error)}\n`))
  }
  /** @type {Record<string, Uint8Array>} */
  const changed = {}
  /** @type {string[]} */
  const deleted = []
  if (status === 'completed') {
    const present = new Set(JSON.parse(pyodide.globals.get('_midinero_list_workspace')()))
    for (const path of present) {
      const bytes = pyodide.FS.readFile(`${WORKSPACE}/${path}`)
      const before = job.files[path]
      if (!before || !sameBytes(before, bytes)) changed[path] = bytes
    }
    for (const path of Object.keys(job.files)) if (!present.has(path)) deleted.push(path)
  }
  const out = stdout.result()
  const err = stderr.result()
  postMessage({
    type: 'result',
    id: job.id,
    status,
    exit_code: status === 'completed' ? outcome.exit_code : null,
    interrupted: outcome.interrupted,
    stdout: out.text,
    stderr: err.text,
    stdout_truncated: out.truncated,
    stderr_truncated: err.truncated,
    changed,
    deleted,
  })
}

self.onmessage = (/** @type {MessageEvent} */ event) => {
  const message = event.data
  const work = message.type === 'init' ? init(message) : run(message)
  work.catch((error) => {
    postMessage({ type: 'fatal', id: message.id ?? null, error: String(error?.stack ?? error) })
  })
}
