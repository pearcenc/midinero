# 0464 — Offer a backup before a Money import into a database with data

**Found:** #0453's breakdown.
**Affects:** `backend/app/services.py`, `backend/app/api/import_money.py`,
`frontend/src/views/ImportMoneyView.vue`
**Depends on:** #0453, #0457, #0460

## What would close this

- When the database already holds accounts or transactions, the wizard offers
  an automatic backup (#0457) with reason `money-import`, on by default. The
  commit does not start until the backup is verified, and the summary names it
  and says it holds the database as it was when the backup was taken, which
  leaves out any change made between then and the import.
- If the backup fails, or automatic backups are unavailable (outside the
  desktop shell), the wizard says so and continues only on an explicit choice.
- The summary says how to go back: File › Restore from Backup…, which opens in
  the folder holding this backup.
- An import into an empty database offers no backup.
