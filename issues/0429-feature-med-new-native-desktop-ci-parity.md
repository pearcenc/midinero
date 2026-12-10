# 0429 — Run the same desktop tests on macOS and Windows

**Found:** reviewing the local test commands and native CI jobs before open sourcing.
**Affects:** `scripts/run-desktop-tests.mjs`, `scripts/check_payload.py`,
the native bundle runners, and [the roadmap](../ROADMAP.md).
**Blocks:** #0430, #0431, #0432, #0433

## What happens

GitHub CI runs the Electron checkout and payload checks on macOS and selected
copied-bundle and installer tests on Windows. Make the shared desktop checks
runnable on both native hosts so [#0478](0478-feature-med-new-native-test-runners.md)
can include them in the shared test gate.

## Why it matters

A developer should be able to run the shared tests before pushing from either
native host. Windows CI currently misses coverage for shared behavior such as
database switching, shell lifecycle, and sandbox execution.

## Stories and order

#0430 ports the payload check independently. #0432 shares the copied-bundle
suites, #0433 makes the Budget tests portable, and #0431 enables the Electron
checkout suite on Windows.

## What would close this

- Electron checkout tests, payload checks, and shared copied-bundle tests run on
  macOS arm64 and Windows x64 with the pinned native toolchains and disposable data.
- Each operating-system-specific test has an explicit platform condition and
  reason. The Windows installer lifecycle and macOS-specific app checks run
  separately on their respective hosts.
- All attached stories are closed.
