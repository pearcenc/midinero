# 0431 — Run the Electron checkout suite on Windows

**Found:** #0429's comparison of the native desktop jobs.
**Affects:** `scripts/run-desktop-tests.mjs`, `desktop/e2e/` (`shell`,
`lifecycle`, `switching`, `files`, `localhost`, `sandbox`, `report-boundary`),
`.github/workflows/ci.yml` (`windows-desktop`)
**Depends on:** #0429, #0433

## What happens

`10e8ea1` removed `run-desktop-tests.mjs` from the Windows job, so the checkout suite is absent
from the Windows CI job. The suite covers what differs most on
Windows:

- the backend lifecycle: quitting leaves no backend and no stale WAL; a second
  launch starts no second backend; closing desktop stdin lets the backend
  checkpoint SQLite, which is the Windows shutdown path from #0389;
- file switching: `<file>.lock`, Replace moving a file and its sidecars to the
  trash, refusing a locked file;
- pure logic in `files`, `localhost` and most of `lifecycle`, which has no
  platform dependency at all.

The sandbox is supported on Windows since `ebe7cec`, and `sandbox.spec.ts` no
longer skips there. But the runner still skips the Pyodide fetch on win32, left
over from `d933c02`, and runs the fetch with a hard-wired `python3`. Without the
Pyodide files the shell offers no channel, so the sandbox spec would fail on
Windows even if it ran.

The checkout `shell.spec.ts` Budget test also clicks a bar found by
`pointOfColor` in `desktop/e2e/chart-pixels.ts`, which matches exact RGB, the
same lookup #0433 deals with in `bundle.spec.ts`.

## What would close this

- The Windows job runs `run-desktop-tests.mjs`.
- The runner fetches the Pyodide files on Windows too, using the checkout's
  `backend/.venv/Scripts/python.exe` as it already does for
  `disposable_db.py`, and the sandbox spec runs.
- Each test that cannot pass on Windows is skipped by name, with the reason in
  the test. The `shell.spec.ts` Budget test shares the portable bar lookup
  from #0433.
- Any remaining POSIX-specific code found when the suite runs uses the
  platform's equivalent instead of being skipped.
- If a test exposes a Windows defect, it is filed as its own bug. #0427 is the
  POSIX counterpart to watch.
