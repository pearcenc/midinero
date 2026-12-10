# 0434 — Drop the glob and minimatch OSV ignores once their fixes resolve

**Found:** CI run 41215356228 for `c5e7ed1`, 2026-10-31: the supply-chain gate
failed on two advisories published 2026-10-30, so the container release was
skipped.
**Affects:** `scripts/osv-scanner.toml`, `frontend/pnpm-lock.yaml`,
`desktop/pnpm-lock.yaml`, [`docs/supply-chain.md`](../docs/supply-chain.md)

## What happens

OSV reports GHSA-3g3m-2fjr-6pw4 (CVE-2026-118773) against `glob` 9.0.0–14.0.1
and GHSA-g3hv-75wg-m249 (CVE-2026-118764) against `minimatch` 7.0.0–11.0.0. The
`minimatch` advisory was narrowed on 2026-11-04 to start at 7.0.0, so the
`minimatch` 3.1.5 that eslint 9 pulls in is no longer flagged.

Scanned without the ignores on 2026-11-10, after `@vue/test-utils` moved to
2.5.1 (js-beautify 2, `editorconfig` 3), the lockfiles hit:

| Lockfile | Advisory hits | Pulled in by |
|---|---|---|
| frontend | `glob` 13.0.6 | `@vue/test-utils` 2.5 → js-beautify 2 (`^13.0.6`) |
| frontend | `minimatch` 10.2.6 | `@typescript-eslint/typescript-estree` (`^10.2.2`), `editorconfig` 3 (`~10.2.4`) |
| frontend | `minimatch` 9.0.9 | vue-tsc 2 (`@vue/language-core` 2.2.12); vue-tsc 3 drops it |
| desktop | `glob` 13.0.6 | `@electron/packager` → `@electron/asar` (`^13.0.2`) |
| desktop | `minimatch` 10.2.6 | `@electron/asar` (`^10.0.1`) and the eslint stack |

**`glob`:** 13.0.7 (2026-11-06) backports the fix ("do not continue walking after
signal abort") to the 13 line, which every parent above accepts. It clears the
7-day cooldown on 2026-11-13. OSV still lists only 14.0.2 as fixed, so the
scanner keeps flagging 13.0.7 until the advisory records the backport.

**`minimatch`:** the only fix is 11.0.1 and later. No current parent accepts 11:
eslint 10 asks `^10.2.6`, `@eslint/config-array` `^10.2.4`, typescript-estree
8.72.2 `^10.2.2`, `editorconfig` 3.0.2 `~10.2.4`, `@electron/asar` 4.3.1
`^10.0.1`.

The 2026-10-31 assessment found neither advisory reachable here, and it still
holds against the tree above. Both stay ignored until 2026-11-30 in
`scripts/osv-scanner.toml`:
- **`glob`:** an aborted walk keeps reading directories. No caller passes an
  `AbortSignal`. The only real call is asar's crawl of our own build directory;
  js-beautify 2 still uses `glob` only in its CLI, which `@vue/test-utils` does
  not run.
- **`minimatch`:** a pattern an attacker writes can blow up CPU and memory, but
  only with `optimizationLevel` ≥ 2. Direct callers use the default of 1. `glob`
  raises it to 2, but its patterns are our own paths.
- Every pattern comes from repo configuration. Both packages are dev and build
  tooling, so neither the container image nor the desktop bundle ships them.

## Why it matters

An ignore that outlives its reason hides the next advisory against the same
package. The expiry makes the gate fail again on 2026-12-01, and that would
block releases a second time.

## What would close this

- Both lockfiles resolve a `glob` and a `minimatch` that OSV records as fixed,
  through normal resolution with no cross-major override, and both entries are
  deleted from `scripts/osv-scanner.toml`. For `glob` that is 13.0.7 once OSV
  lists the backport; for `minimatch` it is 11.0.1 or later.
- Or, if an entry still cannot go by 2026-11-30, the assessment is repeated
  against the then-current dependency tree and that entry's expiry moved, with
  the reason updated.

The `Advisory ignores` section of `docs/supply-chain.md` matches what is in the
file.
