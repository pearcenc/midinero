# 0468 — Start setup once and choose the backup location first

**Found:** #0467's first-start wizard request.
**Affects:** Desktop startup, frontend routing, app-wide settings and backup UI
**Depends on:** #0467, #0466

## What happens

The wizard needs a durable app-wide lifecycle and a first step that establishes
where automatic backups go before the user imports financial data.

## What would close this

- A fresh desktop setup opens the wizard with backup, Money import and AI
  connection as the ordered steps. Progress and navigation are accessible by
  keyboard and clearly show which steps are saved, skipped or still needed.
- Use dedicated guided screens that can occupy the full app content area,
  with one focused task, plain-language instructions and a clear next action.
  Reuse existing UI primitives and service calls where practical; onboarding
  can add specialized components instead of showing whole Settings pages.
  Support substeps within import and AI setup without losing overall progress.
- Store minimal setup progress and completion through the existing app-wide
  settings seam, separate from the database's Money import record. Do not
  duplicate backup/provider configuration in wizard state or store passwords,
  credentials, uploaded files or parse results there.
- Backup selection reuses #0466, including a native folder chooser, a remembered
  cloud-synced destination, validation and its local fallback. Explain when
  backups remain local. A failed destination choice is not shown as protected.
- Restarting during setup resumes without repeating saved choices. Completion
  suppresses automatic setup on later starts, upgrades and database switches.
  Define existing-installation detection so current users keep their data and
  configuration without being treated as a fresh installation on upgrade.
- Closing the wizard/app before Finish does not mark setup complete. Step-local
  errors allow retry. Skipping optional setup is explicit; no silent changes
  to existing settings or financial data occur on navigation.
- Browser/container entry points do not offer desktop filesystem operations.
  Cover fresh setup, interrupted setup, existing installations and database
  switching using disposable settings/database files, and update affected
  architecture documentation when the behavior lands.
