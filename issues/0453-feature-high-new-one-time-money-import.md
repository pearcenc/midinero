# 0453 — One MS Money import per database, then the import is disabled

**Found:** Code review on 2026-11-23 of what happens when a `.mny` is imported a
second time, or when a different `.mny` is imported after the first. The
behaviours below were read from the code; none was reproduced against a file.
The first draft of this feature made a second import harmless; it was
simplified the same day to allow only one.
**Affects:** `backend/app/services.py` (`preview_money_import`,
`commit_money_import`, `_upsert_series`), `backend/app/importmoney.py`,
`backend/app/mnymoney/bills.py`, `backend/app/repositories.py`,
`backend/app/models.py`, `backend/app/schemas.py`,
`backend/app/api/import_money.py`, `frontend/src/views/ImportMoneyView.vue`,
`frontend/src/views/SettingsView.vue`, `frontend/src/api/importMoney.ts`,
[`docs/architecture.md`](../docs/architecture.md),
[`docs/database.md`](../docs/database.md),
[`docs/testing.md`](../docs/testing.md)
**Blocks:** #0459, #0460, #0461, #0462, #0463, #0464

## What happens

A Money import is meant to happen once: it moves a user's books out of Money
and into the app, and the app is the record from then on. Nothing stops a
second import, and a second import can damage the database without a sign.

An import decides what already exists by three keys, all in
`commit_money_import`:

| Thing | Matched by | On a match |
|---|---|---|
| Account | name, case-insensitive (`repo.get_account_named`) | reused; `opening_balance` overwritten with the file's `ACCT.amtOpen` |
| Series (bill or deposit) | `(kind, payee, account)`, newest active (`repo.get_recurring_by_natural_key`) | amount, frequency and next date overwritten |
| Posted transaction | `fitid = "mny:<htrn>"` within the account | skipped |

### What a second import does today

- **Renaming an account in the app duplicates it**, and every posting is
  inserted again, so the balance is counted twice.
- **Anything deleted in the app comes back**: an account with its history, a
  transaction, or a series.
- **Edits to a series are overwritten**, and its next due date can move
  backwards, so a payment already recorded shows as due again.
- **The opening balance is overwritten**, including one the user corrected.
- **A label renamed or deleted in the app is recreated under its old name.**
- **A different file drops and duplicates transactions.** `htrn` is a record
  handle inside one file, so the second file's `mny:123` is skipped as already
  imported though it is a different transaction, and a transaction present in
  both files is usually inserted twice.

Making each of these harmless needs a record of every imported Money handle per
source file, recognition of the same file across edits in Money, a stored label
mapping, and a choice for every collision. That is a large design for a step a
user takes once.

### What the first import does today

These affect the one import everyone runs, and they stay in scope.

- **Two series can collapse into one.** The key is `(kind, payee, account)`, and
  `create_recurring` commits each series as it goes. If a file holds two series
  with the same payee, kind and account (two policies with one insurer, two
  paychecks from one employer), the second finds the first and overwrites it.
  One schedule is lost and the summary's count is one short. Money's own series
  handle, `hbill`, is read by `bills.build` and then discarded.
- **A finite series imports as endless.** `create_recurring` is always called
  with `remaining_count=None`, though `BILL.cInstMax`, `iinstNextUnpaid` and
  `dtMax` say how many instances remain and when the series ends. A loan with
  five payments left is forecast forever.
- **Series get no label and no memo.** `bills.build` returns the template's
  category and memo; `normalize_row` drops both. Entering an imported bill
  creates an unlabelled ledger row beside labelled history for the same payee.
- **One bad series refuses the whole file.** An unsupported frequency, a
  missing next due date or an empty payee raises `ValueError` in
  `normalize_row`, and the parse fails with that message.
- **A name match with an existing account merges into it without asking.** An
  account made by hand, or bound to a bank by QFX, that shares a Money
  account's name is reused and its opening balance overwritten. Transactions
  already imported from the bank are imported again from Money, because the two
  sources have different fitids.
- **The preview does not say whether a label name is new.** A category whose
  default name equals an existing, unrelated label is merged into it.
- **The commit is not atomic.** Accounts and series are committed one at a time
  by `create_recurring`, before the postings. A failure while inserting
  postings leaves accounts and schedules without their history.
- **A refused commit can lose the preview.** The cached parse is consumed
  before the writes, so a failure after that means uploading the file and
  typing the password again.

### Decisions

**A database takes one Money import.**

- A successful commit writes an *import record* in the same transaction as the
  rows it imports: the file's name as uploaded, when it was imported, and the
  summary. The database holds at most one, and the schema enforces that, so two
  concurrent commits cannot both succeed.
- Once the record exists, Money import is disabled for that database. The parse
  and commit endpoints refuse with a stable code and a sentence, before reading
  the upload or asking for the password. Settings › Imports shows the entry
  disabled, with what was imported and when. The wizard's route shows the same
  notice instead of the upload step.
- A user who wants to import again starts a new database (File › New… in the
  desktop app) and imports into that. Restoring a backup taken before the
  import (#0452) also brings the import back, because the record is in the
  database.
- A database that already holds a Money import made before this feature is
  recognised by its `mny:` fitids. The migration that adds the record writes
  one for it, with the file name unknown and the date of its earliest imported
  row.
- Nothing about re-importing survives: no refreshing of a series, no
  `override_conflicts` in the commit response (#0323), no dedup of postings
  already imported. Each of those existed only for a second import.

**Accounts are always created new.**

- Every Money account the user keeps becomes a new app account with the file's
  opening balance. An import never adds to, renames or changes an existing
  account.
- A Money account whose name is already used by an app account blocks the
  import until the user renames it in the preview or leaves it out. Leaving an
  account out also leaves out its postings and its series.
- There is no duplicate check against bank rows, because postings only ever go
  into accounts the import creates.

**Bills and deposits.**

- A series is identified by its Money handle within the import, never by payee,
  so two series with the same payee, kind and account are two series.
- A series carries its label (through the same mapping as postings), its memo,
  and its end: the remaining count from `cInstMax` and `iinstNextUnpaid`, or
  the end date from `dtMax`.
- A series that cannot be imported is left out, listed with its payee and the
  reason, and the rest of the file is imported.

**Labels.** Every row of the label mapping says whether its label exists already
or will be created. Choosing an existing label is allowed and is the user's
decision. The rules of #0390 and #0392 otherwise stand.

**The commit** adds exactly what the preview listed, with the import record, in
one transaction, or writes nothing. A refused or failed commit keeps the preview
usable without uploading the file or typing the password again.

**Errors and the summary.** Blockers (a name in use, an ambiguous category) stop
the import until resolved; a series left out needs acknowledging. Errors say
what happened and what to do next, beside the step that failed: the password or
file could not be read, the decoder is unavailable, the file is too large
(#0444), another import is running (#0446), the preview expired, the database
already holds an import, the user is read-only. The summary lists per account
what was added, a balance check against the file (equal, since every account is
new; a difference is a defect and is shown), anything left out and why, and the
backup's name when one was taken. It is stored on the import record and shown
under Settings › Imports.

**Backup.** An import into a database that already holds data offers an
automatic backup first, on by default (#0452). When none is available, the
wizard says so and continues on the user's say-so. An import into an empty
database needs none: File › New… is the way back.

**Settings › Imports.** Proposed copy before an import:

> **Import MS Money**
> Moves your accounts, transactions, and scheduled bills and deposits from a
> Money (.mny) file into this database. You can import once: after that, this
> app is your record and Money import is turned off for this database.

and after:

> **Import MS Money** — done
> Imported `<file name>` on `<date>`. To import again, start a new database.

### Open questions

- **Transfers.** How a transfer in Money, posted or scheduled, should arrive is
  not settled here. Each leg currently imports as its own posting.

### Non-goals

- A second import of any file into the same database.
- Keeping the app in step with a Money file that is still in use.
- Adding Money history to an account that already exists in the app.
- Removing or undoing an import from the app. A new database, or restoring a
  backup (#0452), is the way back.
- Writing anything back to a Money file.
- Marking occurrences entered from imported history. The decision recorded in
  `importmoney.py` stands.

### Stories, in order

1. #0459 — **Atomic commit.** One transaction for accounts, series, postings and
   labels; a failure writes nothing and keeps the preview.
2. #0460 — **One import per database.** The import record, the refusal, the
   migration for earlier imports, Settings › Imports, and removing the re-import
   paths.
3. #0461 — **Accounts always new.** Names in use block, leaving an account out.
4. #0462 — **Series.** Identity by handle, label, memo, finite series, and
   leaving out a series that cannot be imported.
5. #0463 — **The wizard.** The new-or-existing label mark, blockers, error
   wording, the balance check and the stored summary.
6. #0464 — **Backup before import.** Needs #0457.

## Why it matters

A user who imports a second time can today duplicate whole accounts, bring back
what they deleted, reset schedules they edited and drop transactions, with no
sign in the summary. Allowing one import removes all of that at the cost of a
choice most users never make, and leaves the effort for the first import, which
loses a schedule when two series share a payee, forecasts finite loans forever,
can merge into an account it should not touch, and can stop halfway.

## What would close this

- After a successful import, the parse and commit endpoints refuse with a
  stable code, the wizard shows the notice, and Settings › Imports shows the
  entry disabled with the file name and date. A test runs two concurrent
  commits and shows exactly one succeeds.
- A database migrated with `mny:` fitids and no record counts as imported.
- An import creates every account it brings in and changes no existing row. A
  test snapshots every pre-existing row and shows it unchanged.
- A Money account whose name is in use cannot be imported until renamed or left
  out.
- A file with two series sharing payee, kind and account produces two series.
  A finite series imports with its remaining count or end date, and a series
  carries its label and memo. A series that cannot be imported is listed with
  a reason and does not stop the import.
- A commit that fails at any point leaves the database as it was, and the
  preview can be committed again without re-uploading.
- Every blocker and error above reaches the user as a sentence in the wizard,
  and each has a test.
- The list of additions and the balance check are pure functions with unit
  tests at 100% coverage, per `docs/testing.md`.
- `docs/architecture.md` describes the one-import rule and the atomic commit;
  the sections on source-label mapping and Money re-import (#0323) no longer
  describe a re-import. `docs/database.md` describes the import record.
- Every story attached to this feature is closed.
