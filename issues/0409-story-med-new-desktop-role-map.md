# 0409 — Edit the tailnet role map from the desktop window

**Found:** Design discussion for #0405 (option a: the person at the computer
decides who gets Admin).
**Affects:** `backend/app/config.py`, `backend/app/settings_file.py`,
`backend/app/authz.py`, `backend/app/api/settings.py`,
`backend/app/config_diagnostics.py`, the Settings UI,
[`docs/architecture.md`](../docs/architecture.md) § *What deliberately did not
move*, § *Two roles, held in configuration*, § *Identity headers are kept, and
unadvertised*, and the configuration-split table
**Depends on:** #0405, #0407, #0408

## What happens

`MIDINERO_IDENTITY_ROLES` is environment-only on purpose: an unproxied request
already resolves to Admin, so if it could also edit the role map, the role
boundary would mean nothing. Desktop users don't set environment variables,
so with tailnet access on, every remote user would be stuck at `ReadOnly`.

This story moves the map, **in desktop launches only**, to a place only the
desktop window can reach:

- **Storage.** The app-wide settings file (#0425) is the map's only home,
  never a database file. It is a dedicated `tailnet_role_map` key in
  `backend/app/settings_file.py`, validated there like `custom_model_sources`
  and `help_dismissals` rather than a registry setting: a list of
  `(login, role)` pairs normalised with `identity.normalize_login`, read and
  written through its own desktop-only endpoint. In a desktop launch
  (`MIDINERO_DESKTOP=1`), this is the map's only source. If
  `MIDINERO_IDENTITY_ROLES` is set as well, boot fails rather than picking one.
  Checkout and container launches keep the environment variable as their only
  source and ignore the stored map. In a checkout, the unpackaged desktop
  launch and `make dev` share the repo-root settings file, so the rule keys on
  `MIDINERO_DESKTOP=1`, not on which file holds the map.
- **Who can read and write it.** Only `desktop_client` requests (#0407) can
  see or change the logins. Tailnet requests, including Admin ones, get 403
  on both. The System tab still shows only a **count**.
- **Settings › Tailnet access › People:** add a login, choose `Admin` or
  `ReadOnly`, remove an entry. A login missing from the map is `ReadOnly`
  (`MIDINERO_IDENTITY_DEFAULT_ROLE` keeps its default).
- **Kept away from the agent.** Logins are PII. The map is never served by
  `/api/settings/application`, the configuration diagnostics (which show only
  the count), or any agent tool. An evaluation runs on its own `*.test.json`
  settings file (#0425), which starts without a map.

## Why it matters

Without this, tailnet access is read-only for everyone except the person at
the desktop. With it, the owner can give a second household member full use
from their own device, and a tailnet user can never promote themselves or
anyone else.

## What would close this

- In a desktop launch, mapping a login to `Admin` in the window lets that
  tailnet user write, and removing the entry makes them `ReadOnly` on their
  next request, without a restart.
- A tailnet Admin's attempt to read or write the role map gets 403. So does a
  browser request without the window token.
- A desktop launch with `MIDINERO_IDENTITY_ROLES` set fails at boot with a
  message naming the conflict. A checkout launch still reads the variable and
  ignores a map in the shared repo-root settings file.
- A test shows no login from the map is returned by
  `/api/settings/application`, the diagnostics, or any agent tool, and that an evaluation's own settings file
  starts without it.
- [`docs/architecture.md`](../docs/architecture.md) records the map's new home
  for desktop launches: § *What deliberately did not move* and § *Two roles,
  held in configuration* stop calling `MIDINERO_IDENTITY_ROLES` the only
  source, its "Nothing about identity is persisted" claim is corrected, and
  the configuration-split table lists the map in the settings file.
