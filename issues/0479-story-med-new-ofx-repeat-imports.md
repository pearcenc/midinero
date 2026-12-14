# 0479 — Verify account matching and duplicate detection on repeat OFX imports

**Found:** Review of statement import coverage for the README Features section.

**Affects:** Bank and credit card statement previews and imports in `backend/app/services.py`.

## What happens

The [OFX 2.x chat upload test](../backend/tests/test_chat_uploads.py) verifies
the first preview and import of a checking statement. The [integration
suite](../backend/tests/test_integration.py) exercises account matching and
repeat imports with QFX fixtures. Both formats share the import logic, but
the tests leave open whether a later OFX statement reliably identifies the
same account and transactions.

## Why it matters

Successive downloads often cover overlapping dates. A missed match can send
transactions to the wrong ledger or count them twice. An overly broad match
can hide a legitimate payment.

## What would close this

Exercise preview and commit through the import API with synthetic OFX 2.x
bank and credit card statements and a disposable test database.

- After the first import, a renamed download resolves to the original account
  using the statement identifiers. Reimporting adds no rows or bindings,
  skips all existing transactions, and preserves opening and current balances.
- A statement bound to one account is rejected for another. A different
  source is rejected for the bound account. Both ledgers stay intact.
- An overlapping statement skips an existing transaction ID (`FITID`) even
  when its posting date changes, inserts each new transaction once, and
  changes the balance only by the net new amount.
- Importing equivalent QFX and OFX statements in either order resolves to the
  same account and leaves one copy of each transaction.
- Cover missing account IDs and missing transaction IDs separately. Verify
  that a missing account ID produces no automatic match and that the
  date-and-amount fallback preserves the count of distinct equal payments
  when the same statement is imported again.
