# 0476 — Run the pinned sandbox harness on Windows

**Found:** the standalone harness fetcher resolves Deno only for macOS and Linux.
**Affects:** `sandbox/fetch.py`, `sandbox/manifest.json`, `sandbox/tests/`,
and [the shared test gate](0478-feature-med-new-native-test-runners.md).
**Depends on:** #0478

## What happens

The standalone sandbox tests use a digest-pinned Deno binary. Windows Electron
uses a separate renderer path, so enabling its tests does not make the Deno
harness runnable on Windows.

## What would close this

- The fetcher resolves, verifies, and runs the pinned Windows x64 asset with the
  correct archive member and executable path, preserving the existing pins and
  behavior on macOS and Linux.
- The standalone harness runs under the same permission restrictions on Windows
  and macOS. The filesystem, environment, process, and network denial assertions
  run on both hosts.
- Any asset or advisory inventory changes pass the existing supply-chain gates.
