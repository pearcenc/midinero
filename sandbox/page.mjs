/**
 * The Electron host's harness page (#0403): a hidden, sandboxed renderer that
 * owns one warm Pyodide worker. The main process reaches it only through
 * `webContents.executeJavaScript`, calling `midineroSandbox.info()` and
 * `midineroSandbox.run(job)`; there is no preload script and no IPC.
 */

import { SandboxRunner } from './runner.mjs'

const runner = new SandboxRunner({ workerUrl: new URL('./worker.mjs', import.meta.url) })

Object.defineProperty(globalThis, 'midineroSandbox', {
  value: Object.freeze({
    info: () => runner.start(),
    run: (/** @type {any} */ job) => runner.run(job),
  }),
})
