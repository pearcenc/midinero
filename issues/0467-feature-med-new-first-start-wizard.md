# 0467 — Guide first startup through backup, Money import and AI connection

**Found:** User request for a one-time first-start wizard, with backup location
first, MS Money import and review screens second, and AI connection last.
**Affects:** Desktop startup, frontend routing, backup settings, Money import
preview and commit, AI settings, app-wide setup state
**Blocks:** #0468, #0469, #0470, #0471

## What happens

Backup setup, importing a Money file and connecting AI are separate workflows.
A new user needs one guided setup in this order:

1. Choose the backup location, including a cloud-synced folder (#0466).
2. Import an MS Money file, review what will be imported, use checkboxes to
   select accounts and scheduled items, and edit destination label names
   before confirming the import.
3. Connect an AI provider using the app's supported connection flows.

Use a guided, step-by-step UI with dedicated onboarding screens that can occupy
the full app window. Reuse existing components and services where practical,
with simplified presentation and extra guidance for first-time users rather
than embedding entire Settings pages. Each screen explains the immediate
choice, what to do and what happens next; AI setup includes connection tests.

This is one app setup, not a wizard repeated for each database. An interrupted
setup resumes; a completed setup stays complete across restarts, upgrades and
File › New… / Open…. Import and AI setup can be explicitly skipped, with their
ordinary Settings entry points remaining available afterward.

## Why it matters

Users can establish protection before importing their books, make deliberate
choices about imported data, and configure AI without discovering several
unrelated settings pages. A reviewed import matters especially because a
database accepts only one Money import (#0453).

## What would close this

- A fresh desktop setup presents the sequence above, with progress, Back and
  Next controls and an explicit Finish. Ordinary startup after completion
  does not show it again. Existing installations are not forced through an
  import or prompted to replace working settings.
- Screens can use the full app content area rather than a small dialog. Show
  one focused task at a time, using substeps where needed. Reuse existing
  inputs, selectors, sign-in controls, validation and services while allowing
  dedicated onboarding components and explanatory copy. Hide unrelated
  advanced settings until requested, and retain accessible navigation and
  usable layouts at supported window sizes.
- Backup uses #0466's destination policy and native folder selection. Restore
  remains a native file picker in the backup folder, not a custom timeline.
- Import offers review before any financial rows are written. Account and
  schedule checkboxes, account naming and label mapping feed the same validated
  preview and atomic commit used by the standalone importer. Show omissions,
  warnings, blockers and the final summary; do not add a second import engine.
- Renaming a destination label in the preview affects the incoming mapping,
  not unrelated existing labels. Excluding an account also excludes its history
  and schedules. Skipping a label mapping does not drop its transactions.
- The one-import record remains database-scoped; wizard completion remains
  app-wide. An interrupted wizard never repeats a successful import.
- AI connection reuses Settings' supported providers, credential storage and
  connection flows, with guided choice → sign-in/credentials → model selection
  → connection test substeps. A real test must succeed before the step claims
  AI is ready; saved credentials or a fetched model list alone are insufficient.
  No AI connection is required to parse or review Money.
- The wizard can finish after explicit skips and does not automatically reopen
  for them later. Settings provides the deferred tasks. Failures remain
  actionable at the affected step without losing earlier successful setup.
- Each attached story is closed, and affected engineering documents describe
  the delivered startup, persistence, configuration and import contracts.

## Stories, in order

1. #0468 — Wizard lifecycle, app-wide progress and backup-location step.
2. #0469 — Shared import review screens with selection and label editing.
3. #0470 — Integrate the reviewed import into first-start setup and resume it
   safely around the one-import commit.
4. #0471 — AI connection, completion and deferred setup entry points.
