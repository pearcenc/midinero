# 0477 — Share one test command between native checkouts and CI

**Found:** macOS Make targets and Windows PowerShell steps run different subsets.
**Affects:** `Makefile`, `.github/workflows/native-build.yml`, `README.md`,
[`docs/testing.md`](../docs/testing.md), and [the shared test gate](0478-feature-med-new-native-test-runners.md).
**Depends on:** #0478, #0430, #0431, #0432, #0433, #0474, #0475, #0476

## What happens

The portable runners need one entry point so a developer can reproduce the
shared native CI checks before pushing. Keep each suite callable on its own for
focused runs.

## What would close this

- A single documented command runs the shared suites on macOS arm64 and Windows
  x64, reports each suite's result, and exits nonzero on failure. The README
  gives the same locked setup on both hosts.
- Native pull-request CI uses the same command. Its output makes the suite
  selection and platform-specific skips visible. The Linux jobs keep their
  existing coverage.
- Windows installer lifecycle and macOS-specific app checks have separate
  commands and run in the appropriate CI job.
- Existing Make entry points remain usable. A fresh checkout on each platform
  passes the documented shared gate with disposable databases and settings.
