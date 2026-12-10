import console from 'node:console'
import { createServer } from 'node:http'
import { argv } from 'node:process'

import { createServer as createViteServer } from 'vite'

// Vite's listen(0) falls back to its default dev port.
const vite = await createViteServer({
  cacheDir: argv[2],
  server: { middlewareMode: true, hmr: false },
})
const server = createServer(vite.middlewares)
server.listen(0, '127.0.0.1', () => {
  console.log(`Vite listening on http://127.0.0.1:${server.address().port}`)
})
