# 0470 — Run the reviewed Money import inside first-start setup

**Found:** #0467's required backup → Money import → AI sequence.
**Affects:** First-start wizard, shared Money importer, import record and summary
**Depends on:** #0467, #0468, #0469, #0460, #0464

## What happens

The wizard needs to carry a user from backup setup through file selection,
review, explicit commit and summary before moving to AI connection. It must
respect the database's one-import contract even if setup is interrupted.

## What would close this

- The second step offers a Money file chooser, password entry when necessary,
  the shared review screens (#0469), a final import confirmation and the
  stored result summary. Next/Back alone never commits an import.
- Explain the one-import rule before committing. Reuse #0464's backup offer
  for a database with existing data and show any backup failure before the
  user's explicit choice to proceed. Parsing and review require no AI setup.
- A user can explicitly skip Money import and proceed to AI connection; this
  does not mark the database as imported or prevent importing later in
  Settings. An already-imported database shows its record and proceeds without
  offering another upload.
- When resumed after a successful commit, reconcile against the authoritative
  import record and show the summary rather than submitting again. Handle a
  database switch during setup explicitly so a preview cannot be committed to
  different books. Retry after failure follows the importer's atomicity and
  preview-lifetime rules.
- Do not persist the Money password or upload in wizard progress, expose the
  password in argv/logs, or send the file to AI. If a preview is lost on restart,
  explain that the user must select the file and enter its password again.
- Disposable-data integration checks cover skip, successful import, failed
  commit, restart immediately after commit, expired preview and database
  switching. Update affected architecture documentation when delivered.
