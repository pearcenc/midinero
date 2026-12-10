# 0427 — The backend outlives a shell that is killed, and the next launch refuses the file

**Found:** smoke-testing the 2026-10-29 copied desktop build
on the build Mac. A Playwright driver aborted mid-run and killed Electron; the
bundled backend kept running, and was then reproduced with `kill -9`.
**Affects:** `desktop/src/main.js` (backend spawn and the exit handlers),
`backend/app/serve.py`; macOS and any POSIX build. #0312, #0426.

## What happens

On POSIX the shell spawns the backend `detached: true`, in its own process
group, with stdin `ignore` (`main.js`, `spawn(layout.python, …)`). It is stopped
only by the shell's own handlers: `window-all-closed` calls `app.quit()`, and
`will-quit` and `SIGINT`/`SIGTERM`/`SIGHUP` signal the group. Nothing on the
backend's side notices its parent going away. Windows does: there the backend
gets a stdin pipe and `MIDINERO_DESKTOP_STOP_ON_STDIN_EOF=1`, and `serve.py`
stops it when the pipe closes (#0389).

So when the shell dies without running those handlers — `kill -9`, Force Quit,
a main-process crash, a test driver tearing it down — the backend is reparented
to launchd and keeps serving, holding the database, its `-wal`/`-shm` and its
`.lock`.

Reproduced against the installed `/Applications/midinero.app` with a scratch
`MIDINERO_APP_DIR`:

```text
  PID  PPID  PGID COMMAND                       (shell running)
94154 94048 94154 …/runtime/bin/python3 -m app.serve
                                                (after kill -9 94048)
94154     1 94154 …/runtime/bin/python3 -m app.serve
app dir: midinero.db  midinero.db-shm  midinero.db-wal  midinero.db.lock
```

Relaunching the app then shows the failure page:

```text
midinero could not start
migrations exited with code 1: error: …/app/midinero.db: This file is open in
another copy of midinero.
```

There is no other copy on screen. The only way out is to find the
`python3 -m app.serve` process and kill it by hand.

## Why it matters

The user is locked out of their own file by a process they cannot see, and the
error tells them to quit something that isn't visible. Nothing is lost — the
orphan still holds the WAL and checkpoints it when it stops — but the app is
unusable until someone who knows to look for the process kills it. It also
leaves a loopback server running indefinitely after the user believes the app
has quit.

One candidate fix: enable that stdin-EOF path on POSIX too, spawning the
backend with a stdin `pipe` and setting the variable on every platform. The OS
closes the pipe however the shell dies.

## What would close this

- A backend whose shell is killed with `SIGKILL` exits on its own within a few
  seconds, closing its pool so the `-wal`/`-shm` files are checkpointed away
  and the `.lock` is released.
- Relaunching after that opens the same file normally.
- A desktop test kills the shell with `SIGKILL` and asserts both, on macOS.
