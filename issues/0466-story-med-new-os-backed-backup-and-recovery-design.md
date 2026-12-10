# 0466 — Automatically back up to a cloud-synced folder

**Found:** User discussion: users should not have to remember where they saved
backups or reliably manage files. The backup location is the suitable place for
cloud folder synchronization.
**Affects:** Desktop automatic-backup policy, backup destination settings,
backup status and restore UI on macOS and Windows

## What happens

The desktop app stores automatic backups under `<app dir>/backups`. These local
copies protect selected operations but have no deliberate off-device destination.
Manual backup and restore require users to manage filesystem locations.

Keep the working SQLite database in app-managed local storage. Put completed,
verified backup snapshots in a cloud-synced folder, using the user's existing
OS/cloud setup where available. Moving the live database into Documents or a
cloud-synced folder is outside this story.

## Why it matters

Automatic snapshots in a cloud-synced destination can support recovery after
loss of the computer without relying on repeated manual backups. Users should
be able to open the backup folder from Restore without remembering its location,
then select the backup file they want.

## What would close this

- Offer a cloud-synced backup destination on macOS and Windows, evaluating
  iCloud Drive and OneDrive integration against current official platform
  documentation. Discover configured folders through supported mechanisms
  where possible; do not assume an English path, an installed client, or a
  signed-in account. Allow another user-selected synchronized folder.
- Explain and obtain the user's choice before writing financial backups to a
  cloud-synced destination. Remember that choice app-wide. Provide a clear
  local fallback when cloud storage is unavailable or declined, and state the
  Linux behavior explicitly.
- Keep the live database and SQLite sidecars local. Create snapshots through
  the existing verified-copy seam and publish only complete, verified backup
  files to the synchronized destination; intermediate copy files stay outside
  it. Never overwrite the working database as part of taking a backup.
- Back up automatically without requiring users to remember a menu command.
  Define a cadence that protects ordinary edits as well as existing
  operation-triggered backups, with explicit retention and naming policies.
- Preserve a local recovery copy when the destination is offline, full,
  unmounted or otherwise unwritable; retry pending copies when available.
  Backup failures and gaps in protection are visible and actionable.
- Distinguish a verified backup written to the synchronized folder from a
  confirmed cloud upload. Do not claim remote protection when upload status
  is unknown. Explain that sync deletion and provider retention affect
  recovery; local retention must not unknowingly remove the only usable copy.
- File › Restore from Backup… opens the native file picker in the configured
  backup folder, letting the user select a backup file. Keep descriptive dated
  filenames; a custom restore-point browser or timeline is outside this story.
  If the folder is unavailable, explain the problem and allow browsing to
  another location. Preserve the existing validation, confirmation and safe
  restore sequence for the selected file. Handle online-only files, interrupted
  synchronization and invalid copies safely. Document recovery on a replacement
  computer, including selecting the existing backup folder when necessary.
- Preserve existing databases, local backups, recent-file choices and explicit
  path overrides. Manual backup/export and file-opening remain available.
  Changing the display name must not strand backups or destination settings.
- Verify automatic backup and restore with disposable data on macOS and Windows,
  including redirected folders, offline/unavailable destinations, incomplete
  uploads, deletion/retention behavior and recovery from an existing cloud
  backup folder on a fresh installation. Preserve verified-copy, no-overwrite
  and disposable `.test.db`/`.test.json` protections.
- Update `docs/architecture.md` and `docs/database.md` with the delivered storage,
  scheduling, retention, status and restore contracts. Break this story into a
  feature and dependency-ordered stories if implementation requires several
  independently shippable slices.
