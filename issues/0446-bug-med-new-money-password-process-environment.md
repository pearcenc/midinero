# 0446 — Concurrent Money imports share a process-global password

**Found:** static security hunt #2 at `2e296434`, independently confirmed as
finding 10
**Affects:** `backend/app/importmoney.py`, `backend/app/mnymoney/export.py`; MS
Money import password handling

## What happens

`parse_money_all` writes the request's password to `os.environ["MNYPW"]`, calls
the decoder from a worker thread, and unconditionally removes the key afterward.
`export.run` separately copies the process environment and reads `MNYPW` while
constructing the Java child's environment.

Two overlapping parse requests can overwrite or remove each other's value
before a decoder copies the environment. One import can consequently receive
the other request's password or no password. While set, the secret is also
visible process-wide and is inherited by any code that copies `os.environ`.
The supported app is single-user and the reviewed subprocess seams mostly use
minimal environments, so the review found password confusion and unnecessarily
broad exposure but no external disclosure path.

## Why it matters

The password belongs to one upload and one decoder invocation. Process-global
mutation breaks that isolation, makes otherwise valid imports fail
nondeterministically and gives unrelated concurrent work access to a secret it
does not need. The API already runs decoders through `asyncio.to_thread`, so
overlap is possible even in one backend process.

## What would close this

- Each Money password is supplied only to its own decoder child; parsing does
  not add, replace or remove `MNYPW` in the backend process environment.
- Two deliberately overlapped imports each receive their own password, including
  when one decoder starts, fails or exits while the other is preparing to run.
- Tests use synchronization barriers to prove the overlap and verify the
  process environment is unchanged before, during and after both success and
  failure paths.
