# 0432 — Run the packaged-only desktop specs in CI

**Found:** #0429's comparison of the native desktop jobs.
**Affects:** `scripts/run-bundle-check.sh`, `scripts/run-windows-bundle-check.mjs`,
`desktop/e2e/report-view.spec.ts`, `desktop/e2e/workflow-help.spec.ts`,
`.github/workflows/ci.yml`
**Depends on:** #0429

## What happens

`report-view.spec.ts` covers the packaged report viewer: print, save HTML,
blocked navigation, reopen after restart. `workflow-help.spec.ts` covers help
dismissal surviving a new port. Both skip unless `MIDINERO_BUNDLE` points at a
copied package. The only runners that set it, `run-bundle-check.sh` on macOS
and `run-windows-bundle-check.mjs` on Windows, pass `e2e/bundle.spec.ts` and
then any extra arguments. On Windows CI adds a `--grep` filter (`ci.yml`, the
copied-bundle smoke step). So neither spec runs in CI on either platform.

Passing more spec paths already works, since Playwright ORs file filters. What
is missing is a default that includes every packaged-only spec, and a way to
run less than all of `bundle.spec.ts` without `--grep`.

## What would close this

- Both bundle-check runners drive every packaged-only spec against the copied
  bundle by default, and still accept a narrower list.
- The macOS and Windows jobs both run `report-view` and `workflow-help`.
- A spec that cannot run on one platform is skipped by name with its reason.
