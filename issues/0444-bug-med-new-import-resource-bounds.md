# 0444 — Import paths have no complete resource budget

**Found:** static security hunt #2 at `2e296434`, independently confirmed in
overlapping findings 8 and 15
**Affects:** `backend/app/api/imports.py`,
`backend/app/api/import_money.py`, `backend/app/mnymoney/export.py`,
`backend/app/services.py`; OFX/QFX and MS Money imports

## What happens

The direct OFX/QFX and MS Money routes read their complete multipart
`UploadFile` with no byte bound. Starlette spools a file part after 1 MiB, but
each route then materializes the entire spooled file as one `bytes` object, with
no pre-read limit.

The Money path then writes the full upload, runs the Java decoder with no
timeout or output cap, materializes every dumped row and stores each parsed
preview in the process-global `_MONEY_PARSE_CACHE`. That cache has no TTL,
entry-count limit or byte budget, and an abandoned or failed commit does not
remove its preview. A single large input or repeated uncommitted previews can
therefore consume unbounded memory, temporary disk, CPU, subprocess time or
long-lived backend memory.

The review established these paths statically; it did not send a disruptive
oversized upload. The desktop token and loopback bind constrain who can call the
routes, but development mode and a compromised renderer can still reach them.

## Why it matters

A selected or adversarial import can stall or terminate the one backend that
owns the user's finance application and can consume host resources outside the
request lifetime. Existing parser limits do not protect allocations and work
performed before those checks.

## What would close this

- Every direct import enforces a documented byte limit before the complete body
  is materialized in memory or any domain parser or decoder runs; exceeding it
  returns a bounded, useful error.
- Multipart receipt, parser work, decoder runtime/output and temporary files all
  have finite budgets and are cleaned up on success, rejection, cancellation
  and failure.
- Money previews have finite lifetime, entry-count and retained-byte bounds;
  abandoned previews cannot grow process memory indefinitely and a valid commit
  still consumes its preview exactly once.
- Boundary and over-bound tests cover OFX/QFX and Money imports, a decoder that
  does not terminate, and repeated abandoned Money previews without requiring
  dangerous host-sized fixtures.
