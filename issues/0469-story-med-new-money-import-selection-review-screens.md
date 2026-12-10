# 0469 — Review Money accounts, schedules and label names before import

**Found:** User request for Money review screens with checkboxes and possible
label renaming, as part of #0467.
**Affects:** Shared Money import UI, preview schemas, selection validation and
label mapping in the existing import service
**Depends on:** #0467, #0461, #0462, #0463

## What happens

The importer already exposes editable source-to-label names; #0461 supplies
account exclusion and naming, and #0463 supplies warnings and the summary.
This story presents those contracts as deliberate review screens and adds
scheduled-item selection. First-start setup and the standalone importer share
these screens and the same preview/commit implementation.

## What would close this

- After parsing, review accounts, scheduled bills/deposits and label mappings
  before a final confirmation. Show source names, destination names, counts
  and enough schedule detail to identify the selected items. Review and Back
  navigation do not write financial rows.
- Valid accounts and schedules start selected. Checkboxes control inclusion;
  excluding an account excludes its transactions and schedules, and excluding
  a schedule does not remove historical postings. Counts, warnings and the
  final confirmation reflect the selection. Unsupported schedules remain
  visibly excluded with reasons rather than appearing selectable.
- Account rename and collision rules reuse #0461. Label review lets users edit
  destination names or explicitly choose existing labels, marks new versus
  existing labels, and shows collisions or merges before confirmation. It does
  not rename existing labels globally. Skipping a source-label mapping follows
  existing category/classification precedence without discarding transactions.
- The server validates all selection identifiers and mappings, and the atomic
  commit imports exactly the reviewed selection. No separate preview or commit
  engine is introduced for onboarding. Reject empty or invalid selections with
  actionable messages rather than accidentally consuming the one import.
- Back/Next retains choices while the preview is valid. Expiry and reparsing
  are explicit; a changed file never silently inherits stale selections.
- Disposable-data tests verify inclusion/exclusion, mapping/merge confirmation,
  preview-to-commit agreement and shared standalone/wizard behavior. Update
  affected API and import documentation with the delivered contracts.
