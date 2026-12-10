# 0465 — Define the product display name once and use it throughout the app

**Found:** The macOS app can identify itself as “Electron”. The product is named
`midinero`.
**Affects:** `desktop/src/main.js`, `desktop/src/files.js`, desktop packaging,
frontend branding, product-name references across the runtime and build

## What happens

The app still exposes its inherited midinero name and the Electron runtime's
name. `desktop/src/main.js` calls `app.setName('midinero')`, and
`desktop/src/files.js` builds window titles with a separate `midinero` literal.
The user reports “Electron” as the application title on macOS; which launch
mode and native surface produces that name still needs reproduction.

The display name needs one authoritative definition that both runtime code
and packaging consume.

## Why it matters

Conflicting names make the installed app confusing to identify. A shared name
also makes the next rebrand a small, reviewable change instead of a sweep that
can miss native metadata or user-facing messages.

## What would close this

- One authoritative source defines the current product display name as
  `midinero`. Desktop, frontend and packaging consume or generate
  their display-name values from it; generated copies are checked for drift.
- The macOS application menu and About identity, Dock identity, window titles
  and packaged application metadata show that name. Window titles retain the
  open file's name. Windows executable metadata, shortcuts and installer
  branding use the same source, as do equivalent supported Linux surfaces.
- Reproduce the reported “Electron” identity and verify the fix in both the
  supported development launch and a packaged macOS app. Any platform-imposed
  development-launch limitation is explicit and documented.
- A temporary change to the shared name is reflected across these surfaces
  without editing independent display-name literals. Relevant automated checks
  and native smoke checks establish that the name reaches the delivered app.
- Display branding is independent of stable technical identifiers: changing
  the display name does not implicitly change the `MIDINERO_` environment
  prefix, package identifiers, database names or existing application-data
  discovery. Any intentional change to those contracts is separately decided.
- Update the affected engineering documentation to describe the shared source
  and how a future rebrand works.
