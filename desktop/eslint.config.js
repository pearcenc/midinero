import js from '@eslint/js'
import prettier from 'eslint-config-prettier'
import tseslint from 'typescript-eslint'

export default tseslint.config(
  {
    // `payload/` is a build output: a whole CPython, a JRE and the built
    // SPA (#0313). Nothing in it is this project's source.
    ignores: ['**/node_modules/**', '**/dist/**', '**/test-results/**', 'payload/**'],
  },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    // The main process is Node, not a browser: `process`, `console` and the
    // `node:` builtins are the environment it actually runs in.
    languageOptions: {
      globals: {
        process: 'readonly',
        console: 'readonly',
        fetch: 'readonly',
        setTimeout: 'readonly',
        URL: 'readonly',
      },
    },
  },
  prettier,
)
