import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

import { reportRuntime } from './report-runtime.plugin'

// Vite config for the app dev server. Tests use vitest.config.ts.
export default defineConfig({
  plugins: [vue(), reportRuntime()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    // Proxy backend API calls to the FastAPI service during development.
    // Defaults to the dev backend (:8000); MIDINERO_API_TARGET overrides it to
    // point at another backend. Adapted at config-eval time, so each
    // `vite`/`pnpm dev` process reads the env once.
    // `http-proxy` forwards the inbound request headers unchanged, so a dev run
    // placed behind tsnsrv passes X-Tailscale-User-LoginName /
    // -DisplayName through to the backend and resolves exactly the identity a
    // proxied prod run does (feature #0183, story #0189). Do not add a
    // header-rewriting hook here without preserving them.
    proxy: {
      '/health': {
        target: process.env.MIDINERO_API_TARGET ?? 'http://localhost:8000',
        changeOrigin: true,
      },
      '/api': {
        xfwd: true,
        target: process.env.MIDINERO_API_TARGET ?? 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
})
