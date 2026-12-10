# 0433 — Run the narrow-width Budget bundle test on Windows

**Found:** #0429's comparison of the native desktop jobs.
**Affects:** `desktop/e2e/bundle.spec.ts`, `desktop/e2e/chart-pixels.ts`,
`.github/workflows/ci.yml` (`windows-desktop`)
**Depends on:** #0429, #0432

## What happens

`bundle.spec.ts` has four tests. The Windows job's `--grep` keeps three of them
and drops "the copied package retains label Budget and Budget Only workflows at
narrow width", because its exact chart-pixel lookup does not hold on Windows
graphics. That also drops the parts of the test that have nothing to do with
pixels: label Budget and Budget Only at narrow width.

The pixel lookup is not a separate assertion. `pointOfColor` in
`desktop/e2e/chart-pixels.ts` finds the bar the test clicks to drill into the
ledger, so skipping it by name on Windows would skip the drill-down too.
`chart-pixels.ts` is shared with the checkout `shell.spec.ts` Budget test
(#0431).

## What would close this

- The test runs on Windows.
- The bar lookup tolerates Windows graphics (preferred: a colour tolerance
  that still catches an empty or missing chart), or the click target comes
  from somewhere other than pixels, so the drill-down still runs on Windows.
- The Windows job no longer filters `bundle.spec.ts` with `--grep`.
