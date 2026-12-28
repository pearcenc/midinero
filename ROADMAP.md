# Roadmap

Planned work, in order. This file is forward-looking only: a step leaves it in
its delivering commit, which carries the history. Present behavior and contracts
live in [`docs/`](docs/architecture.md). Each step names its issue;
[`issues/`](issues/) owns acceptance criteria, and `Depends on:` edges define
prerequisites under [issue tracking](docs/issue-tracking.md).

midinero is a local-first desktop app on one SQLite file. Nothing ships before
v1.0; the pre-1.0 no-backwards-compatibility guarantee remains in force.

## Next up

Triaged 2026-11-24 against the open issues and their dependencies. Fix silent
financial-data errors first, then security and desktop reliability, then the
first-start experience. Local setup and recovery come before expanding access
to other devices. Importance stays consequence-based; this ordering does not
promote cosmetic work merely because it fits the current product direction.

1. **Money import integrity, #0453:** #0461 and #0462.
   An initial import can still merge into existing accounts, duplicate bank
   history or overwrite opening balances. Schedules still need their labels,
   memos and finite ends so a finite loan is not forecast forever. These precede
   the other work under the silent-data-loss tier. Do not build onboarding on those behaviors.
2. **Security fixes:** #0445 → #0446 → #0444. The recorded findings are a
   Codex-profile transport bypass that can expose credentials/context, shared
   process-wide Money passwords, and unbounded import resources. Close them
   before the new wizard directs users into AI connection and Money parsing,
   and before enabling tailnet access. Their recorded exposure is conditional;
   none is known to have been exploited, so they do not displace confirmed
   silent financial-data errors.
3. **Reliable, consistently identified desktop app:** fix #0427. Force Quit
   can leave the backend holding the database and prevent reopening. Complete
   #0465 before backup and onboarding adopt the display name.
4. **Protected, guided first startup, #0466 and #0467:** finish the shared
   importer with #0463 and #0464, then build review screens #0469. Implement
   cloud-folder backups #0466 before wizard lifecycle/backup setup #0468;
   integrate import #0470 only after #0468 and #0469, then AI connection and
   Finish #0471. This closes the remaining #0453 stories and builds one
   reviewed importer for both Settings and onboarding. Backup setup precedes
   import in the UI; Restore stays a native picker in the backup folder.
5. **Tailnet access, #0405:** #0406 and #0407 → #0408 → #0409. This follows
   desktop reliability and first-start setup: protect and make the local
   workflow usable before adding a sidecar, remote identity and access policy.

The two branches within step 4 are independent until import integration:
`#0463/#0464 → #0469` supplies reviewed import, while
`#0466 → #0468` supplies backup setup and wizard lifecycle. #0470 joins them;
#0471 follows. Feature parents attach stories rather than blocking their start.

## Open work

### Complete the first Money import — #0453

[Import integrity](issues/0453-feature-high-new-one-time-money-import.md) is the
first priority: new accounts without changing existing ones #0461, and
schedules with labels, memos and finite ends #0462. The remaining UI/backup stories #0463 and #0464
land with the shared importer work in step 4. Do not close this feature until
those stories are complete too. A user who wants another Money import starts a
new database or restores a pre-import backup.

### Security review findings — #0444–#0446

[Provider transport](issues/0445-bug-med-new-codex-profile-plaintext-provider.md)
comes first, then
[password isolation](issues/0446-bug-med-new-money-password-process-environment.md),
then [import resource budgets](issues/0444-bug-med-new-import-resource-bounds.md).
These fixes feed directly into safe AI connection and Money import in the
wizard. Preserve the importer's retry/preview contracts while bounding resources.

### Desktop lifecycle and naming — #0427, #0465

[Stop the orphaned backend](issues/0427-bug-med-new-backend-outlives-killed-shell.md)
and verify reopening after a killed shell.
[Centralize the display name](issues/0465-story-med-new-centralize-product-display-name.md)
as midinero during desktop/package work, verifying the native app
identity and leaving technical identifiers independent of branding.

### Cloud-folder backups — #0466

[Automatically back up to a cloud-synced folder](issues/0466-story-med-new-os-backed-backup-and-recovery-design.md).
Keep the working SQLite database local and publish completed, verified snapshots
to a chosen synchronized destination. Include automatic cadence, local fallback,
retry and truthful protection status. Restore opens a native file picker in
the backup folder so the user can select a dated file. Use the shared display
name where appropriate without stranding older backup locations. This supplies
the first wizard step; direct cloud-provider APIs and a custom restore browser
are not prerequisites for the folder-based workflow.

### One-time first-start wizard — #0467

[First-start setup](issues/0467-feature-med-new-first-start-wizard.md) guides
backup location → Money import and review → AI connection and test. Dedicated
screens can fill the app window, reuse existing controls and services, and
present one focused task at a time with plain-language instructions.

Review #0469 builds on #0461–#0463: account and schedule checkboxes, destination
label editing and a final confirmation feed the existing atomic importer.
Lifecycle/backup step #0468 follows #0466. Import integration #0470 follows both
branches and #0464. AI setup and Finish #0471 come last, with a real model
connection test before claiming success. The wizard resumes interruptions and
stays complete app-wide once finished. Explicitly skipped import/AI setup
remains available in Settings; a successful import is never repeated on resume.

### Tailnet access — #0405

[Reach the desktop app from other tailnet devices](issues/0405-feature-med-new-tailnet-access.md)
through a bundled `tsnet` sidecar. Build and package the sidecar #0406 and trust
identity only through its credential #0407 before settings/sign-in/lifecycle
#0408 and the desktop role map #0409. Keep configuration app-wide, remote access
opt-in, and the sidecar owned by the shell across database switches.

### Repeat statement imports — #0479

[Verify OFX account matching and duplicate detection](issues/0479-story-med-new-ofx-repeat-imports.md)
across repeated, overlapping, and mixed QFX and OFX statements.

### Browser statement handoff — #0482

[Bring a browser-downloaded statement into chat import](issues/0482-story-med-new-browser-statement-handoff.md)
after validating the laptop Playwright connection. Keep the ordinary chat
attachment, import preview, and commit flow.

### Manage tool approvals in chat — #0483

[Manage tool approvals from the chat composer](issues/0483-story-med-new-chat-approval-management.md)
with per-tool and per-service rules for this conversation or future chats.

### Deferred work — #0420, #0449

- [Pyvisor upload transfer](issues/0420-story-low-new-pyvisor-upload-copy.md)
  (#0420): not scheduled. Revisit only if Pyvisor remains useful enough to
  justify upload transfer work; the local sandbox is the default.
- [Unused spending derivation cleanup](issues/0449-story-low-new-remove-unused-spending-module.md)
  (#0449): fold into a backend derivation/coverage cleanup when that area is
  touched. It does not block import, backups, setup or tailnet access.

### Operator steps outside the repository

- **NAS CI runner cleanup:** audit the retired runner pool's controller VM,
  disk and record inventory separately from application delivery.

### Open decisions

The final product name remains undecided; #0465 makes display branding ready
to change. Renaming technical identifiers such as the `MIDINERO_` prefix and
package names remains a separate decision, as does whether the `Dockerfile`
stays alongside the desktop bundle.
