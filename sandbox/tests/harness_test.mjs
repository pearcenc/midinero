/**
 * The harness and the Deno host's boundary, run under the host's own flags
 * (#0400, #0401): `make sandbox-test`, or
 *
 *   deno test --no-prompt --no-config --no-lock --no-remote \
 *     --allow-read=sandbox/worker.mjs,sandbox/vendor/pyodide sandbox/tests/
 *
 * Those are the permissions `backend/app/sandbox_hosts.py` gives the host, so
 * the boundary tests below fail for the reason production would.
 */

import { SandboxRunner, fromBase64, toBase64 } from '../runner.mjs'

const runner = new SandboxRunner({
  workerUrl: new URL('../worker.mjs', import.meta.url),
  graceMs: 1_500,
})
const text = (/** @type {string} */ s) => toBase64(new TextEncoder().encode(s))
const decode = (/** @type {string} */ s) => new TextDecoder().decode(fromBase64(s))

/** @param {unknown} condition @param {string} message */
function assert(condition, message) {
  if (!condition) throw new Error(message)
}

/** @param {string} code @param {Record<string, unknown>} [extra] */
function py(code, extra = {}) {
  return runner.run({ code, timeout_ms: 20_000, ...extra })
}

/** @param {any} result */
function ok(result) {
  assert(
    result.status === 'completed' && result.exit_code === 0,
    `expected success, got ${JSON.stringify(result)}`,
  )
  return result
}

const options = { sanitizeOps: false, sanitizeResources: false }

Deno.test('inline code prints to stdout', options, async () => {
  const result = ok(await py('print(6 * 7)'))
  assert(result.stdout === '42\n', result.stdout)
})

Deno.test('a script runs with its arguments as sys.argv', options, async () => {
  const result = ok(
    await runner.run({
      files: { 'tools/sum.py': text('import sys\nprint(sys.argv[1:], __name__)\n') },
      script: 'tools/sum.py',
      args: ['a', 'b c'],
      timeout_ms: 20_000,
    }),
  )
  assert(result.stdout === "['a', 'b c'] __main__\n", result.stdout)
})

Deno.test('stdout and stderr are kept apart', options, async () => {
  const result = ok(await py('import sys\nprint("out")\nprint("err", file=sys.stderr)'))
  assert(result.stdout === 'out\n' && result.stderr === 'err\n', JSON.stringify(result))
})

Deno.test('output past the cap keeps its head and tail', options, async () => {
  const result = ok(
    await py('for i in range(2000): print(f"line {i:04d}")', { output_cap: 400 }),
  )
  assert(result.truncated, 'expected truncation')
  assert(result.stdout.startsWith('line 0000\n'), result.stdout.slice(0, 40))
  assert(result.stdout.trimEnd().endsWith('line 1999'), result.stdout.slice(-40))
  assert(result.stdout.includes('bytes omitted'), 'expected an omission marker')
})

Deno.test('a failure exits non-zero with its traceback', options, async () => {
  const result = await py('def f():\n    raise ValueError("boom")\nf()')
  assert(result.status === 'completed' && result.exit_code === 1, JSON.stringify(result))
  assert(result.stderr.includes('ValueError: boom'), result.stderr)
  assert(result.stderr.includes('File "<code>", line 2'), result.stderr)
  assert(!result.stderr.includes('_midinero_run'), 'harness frames must not show')
  const exited = await py('import sys\nsys.exit(3)')
  assert(exited.exit_code === 3, JSON.stringify(exited))
})

Deno.test('a timeout keeps partial output and the next job works', options, async () => {
  const result = await py('print("before", flush=True)\nwhile True: pass', {
    timeout_ms: 800,
  })
  assert(result.status === 'timed_out', JSON.stringify(result))
  assert(result.stdout === 'before\n', result.stdout)
  ok(await py('print("after")'))
})

Deno.test('a job stuck past the grace period restarts the interpreter', options, async () => {
  // A JavaScript busy loop never returns to Python to see the interrupt.
  const result = await py('import js\nprint("stuck", flush=True)\njs.eval("for(;;){}")', {
    timeout_ms: 500,
  })
  assert(result.status === 'timed_out', JSON.stringify(result))
  assert(result.stdout === 'stuck\n', result.stdout)
  assert(result.stderr.includes('restarted'), result.stderr)
  ok(await py('print("fresh")'))
})

Deno.test('subprocess and os.system name the missing shell', options, async () => {
  for (const code of [
    'import subprocess\nsubprocess.run(["ls"])',
    'import os\nos.system("ls")',
    'import multiprocessing\nmultiprocessing.Pool(2)',
  ]) {
    const result = await py(code)
    assert(result.exit_code === 1, JSON.stringify(result))
    assert(result.stderr.includes('There is no shell in this sandbox'), result.stderr)
  }
})

Deno.test('globals do not leak between jobs', options, async () => {
  ok(await py('secret = 1'))
  const result = await py('print(secret)')
  assert(result.stderr.includes("NameError: name 'secret'"), result.stderr)
})

Deno.test('changed and new files come back; unchanged ones do not', options, async () => {
  const result = ok(
    await runner.run({
      files: { 'keep.txt': text('same'), 'edit.txt': text('old'), 'gone.txt': text('x') },
      code:
        'open("edit.txt","w").write("new")\n' +
        'import os\nos.makedirs("out", exist_ok=True)\n' +
        'open("out/made.json","w").write("{}")\nos.remove("gone.txt")',
      timeout_ms: 20_000,
    }),
  )
  assert(
    JSON.stringify(Object.keys(result.changed).sort()) === '["edit.txt","out/made.json"]',
    JSON.stringify(result.changed),
  )
  assert(decode(result.changed['edit.txt']) === 'new', 'edit content')
  assert(JSON.stringify(result.deleted) === '["gone.txt"]', JSON.stringify(result.deleted))
})

Deno.test('a workspace module edited between jobs is re-imported', options, async () => {
  const first = ok(
    await runner.run({
      files: { 'helper.py': text('VALUE = 1\n') },
      code: 'import helper\nprint(helper.VALUE)',
      timeout_ms: 20_000,
    }),
  )
  const second = ok(
    await runner.run({
      files: { 'helper.py': text('VALUE = 2\n') },
      code: 'import helper\nprint(helper.VALUE)',
      timeout_ms: 20_000,
    }),
  )
  assert(first.stdout === '1\n' && second.stdout === '2\n', first.stdout + second.stdout)
})

Deno.test('decimal is the C implementation and exact', options, async () => {
  const result = ok(
    await py(
      'import decimal\nassert decimal.Decimal("0.1") + decimal.Decimal("0.2") == decimal.Decimal("0.3")\n' +
        'import _decimal\nprint(decimal.Decimal is _decimal.Decimal, decimal.__libmpdec_version__)',
    ),
  )
  assert(result.stdout.startsWith('True '), result.stdout)
})

Deno.test('numpy and pandas import from the vendored files', options, async () => {
  const result = ok(
    await py(
      'import numpy as np, pandas as pd\n' +
        'df = pd.DataFrame({"a": [1, 2, 3]})\nprint(int(np.sum(df["a"])), pd.__version__)',
    ),
  )
  assert(result.stdout.startsWith('6 3.'), result.stdout)
  const missing = await py('import scipy')
  assert(missing.stderr.includes("No module named 'scipy'"), missing.stderr)
})

// ---- the host boundary (#0401) ---------------------------------------------

/** Run Python that must fail, and return what it printed. */
async function refused(/** @type {string} */ code) {
  const result = await py(
    'import asyncio, js, sys\n' +
      'async def attempt():\n' +
      code
        .split('\n')
        .map((line) => `    ${line}`)
        .join('\n') +
      '\ntry:\n    await attempt()\n    print("ALLOWED")\n' +
      'except BaseException as exc:\n    print("REFUSED", type(exc).__name__, exc)\n',
  )
  assert(result.status === 'completed', JSON.stringify(result))
  assert(result.stdout.startsWith('REFUSED'), `not refused: ${result.stdout}${result.stderr}`)
  return result.stdout
}

Deno.test('fetch to an external host is refused', options, async () => {
  const out = await refused('await js.fetch("https://example.com/")')
  assert(/net access|NotCapable/.test(out), out)
})

Deno.test('fetch to the loopback interface is refused', options, async () => {
  const out = await refused('await js.fetch("http://127.0.0.1:8000/health")')
  assert(/net access|NotCapable/.test(out), out)
})

Deno.test('a WebSocket cannot be opened', options, async () => {
  await refused(
    'ws = js.WebSocket.new("ws://127.0.0.1:8000/")\n' +
      'fut = asyncio.get_event_loop().create_future()\n' +
      'ws.onopen = lambda e: fut.set_result("open")\n' +
      'ws.onerror = lambda e: fut.set_exception(OSError("websocket error"))\n' +
      'print(await asyncio.wait_for(fut, 5))',
  )
})

Deno.test("Python's socket and urllib cannot connect", options, async () => {
  await refused(
    'import socket\ns = socket.create_connection(("127.0.0.1", 8000), timeout=2)',
  )
  await refused('import urllib.request\nurllib.request.urlopen("http://127.0.0.1:8000/", timeout=2)')
})

Deno.test('a host file outside the vendored directory cannot be read', options, async () => {
  const out = await refused('js.Deno.readTextFileSync("sandbox/manifest.json")')
  assert(/read access|NotCapable/.test(out), out)
})

Deno.test('no host file can be written', options, async () => {
  const out = await refused('js.Deno.writeTextFileSync("sandbox/vendor/midinero-sandbox-escape", "x")')
  assert(/write access|NotCapable/.test(out), out)
})

Deno.test('environment variables cannot be read', options, async () => {
  const out = await refused('js.Deno.env.get("HOME")')
  assert(/env access|NotCapable/.test(out), out)
})

Deno.test('no process can be spawned', options, async () => {
  const command = Deno.build.os === 'windows' ? 'where.exe' : '/bin/ls'
  const out = await refused(`js.Deno.Command.new(${JSON.stringify(command)}).outputSync()`)
  assert(/run access|NotCapable/.test(out), out)
})

Deno.test('cleanup', options, () => runner.stop())
