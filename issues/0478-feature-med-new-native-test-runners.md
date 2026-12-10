# 0478 — Run the shared test gate on macOS and Windows

**Found:** a review of the local test runners and native CI jobs.
**Affects:** backend tests and coverage, browser E2E, the standalone Deno
harness, and the shared local and CI test command.
**Blocks:** #0474, #0475, #0476, #0477

## What happens

The backend and browser runners rely on Unix shell tooling, and the pinned
Deno harness lacks a Windows asset. Developers need the same test command
from either native checkout. The final command also brings in the desktop
suites from [#0429](0429-feature-med-new-native-desktop-ci-parity.md).

## Why it matters

Developers can reproduce the shared native CI gate before pushing and run
individual suites while working on the app. Disposable files and isolated
browser test servers keep those runs separate from development data and
processes.

## Stories and order

#0474 supplies the backend gate and disposable workspace that #0475 uses for
browser E2E. #0476 ports the Deno harness independently. #0477 combines those
suites with the desktop checks delivered by #0430–#0433.

## What would close this

- One documented command runs the shared suites from a fresh macOS arm64 or
  Windows x64 checkout with locked toolchains and disposable test data.
  It covers backend tests and coverage, frontend unit tests, browser E2E,
  the pinned Deno harness, and the desktop checks. It needs no Docker or WSL.
- Native pull-request CI uses the same command and reports suite results and
  platform-specific skips. A failed suite makes the command fail. Linux CI
  retains its coverage, and OS-specific desktop checks run separately.
  Local and CI instructions list the same prerequisites and document those
  platform-specific commands.
- All attached stories are closed.
