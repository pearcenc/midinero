# 0461 — Create every imported Money account as a new account

**Found:** #0453's review: a Money account whose name matches an app account is
merged into it without asking.
**Affects:** `backend/app/services.py` (`preview_money_import`,
`commit_money_import`), `backend/app/schemas.py`,
`frontend/src/views/ImportMoneyView.vue`
**Depends on:** #0453, #0460

## What happens

The import reuses any app account with the same name, case-insensitive, and
overwrites its opening balance. An account bound to a bank by QFX gets its
transactions again from Money under different fitids.

## What would close this

- Every Money account the user keeps becomes a new account with the file's
  opening balance. No existing account is reused or changed. A test snapshots
  every pre-existing row and shows it unchanged after the import.
- The preview marks a Money account whose name is in use as a blocker. The
  user renames it in the preview or leaves it out; the commit refuses a map
  that still collides, before any write.
- Leaving an account out leaves out its postings and its series, and the
  preview's counts say so.
- The *Reuse existing* / *Create new* marking in the wizard is gone.
