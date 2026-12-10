# 0463 — Say what a Money import will do and what went wrong

**Found:** #0453's review of the wizard, which reports one error string and
does not say whether a label is new.
**Affects:** `backend/app/services.py`, `backend/app/schemas.py`,
`backend/app/api/import_money.py`, `frontend/src/views/ImportMoneyView.vue`,
`frontend/src/views/SettingsView.vue`
**Depends on:** #0453, #0460, #0461, #0462

## What would close this

- Every row of the label mapping says whether its label exists already or will
  be created.
- The preview carries blockers and warnings, each with a stable code, a
  sentence a user can act on, and the items it concerns: a name in use, an
  ambiguous category, series left out.
- Each error in #0453's list (unreadable file or password, decoder
  unavailable, file too large, another import running, preview expired,
  database already imported, read-only user) reaches the user as a sentence
  beside the step that failed, and each has a test.
- The summary lists per account what was added, a balance check of each
  account against the file, and anything left out and why. A difference in the
  balance check is shown as a defect. The summary is stored on the import
  record (#0460) and can be opened from Settings › Imports.
- The list of additions and the balance check are pure functions with unit
  tests at 100% coverage.
