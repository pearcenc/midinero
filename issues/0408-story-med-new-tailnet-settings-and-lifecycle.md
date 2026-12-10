# 0408 — Turn tailnet access on, sign in, and show its status in Settings

**Found:** Design discussion for #0405.
**Affects:** `desktop/src/backend.js`, `desktop/src/lifecycle.js`,
`desktop/src/main.js`, a new `desktop/src/tailnet.js`,
`backend/app/settings_file.py` (no migration), `backend/app/runtime_settings.py`,
`backend/app/serve.py`, `backend/app/api/settings.py`, `backend/app/config_diagnostics.py`, the
Settings UI, `desktop/e2e/`,
[`docs/architecture.md`](../docs/architecture.md)
**Depends on:** #0405, #0406, #0407

## What happens

With the sidecar (#0406) and the trust boundary (#0407) in place, this story
lets the user turn tailnet access on and off.

- **Settings › Tailnet access**, shown only in the desktop app:
  - **Enable tailnet access** (`tailnet_enabled`, default `false`) and
    **Machine name** (`tailnet_hostname`, default `money`, validated as a DNS
    label) in the app-wide settings file (#0425): `StoredSetting` entries in
    `backend/app/runtime_settings.py` with `per_file=False`,
    `adopt_env=False` and `write_gated=True`, like `desktop_port` and
    `desktop_token_required`, and both names added to `DESKTOP_SETTINGS` in
    `backend/app/api/settings.py`;
  - **Auth key (optional):** a write-only field. The backend writes it as an
    atomic owner-only file under `<application directory>/tailnet/`, as #0358
    does for provider tokens, and reports it only as `configured` or
    `not configured`;
  - a **status line** from the sidecar's latest report;
  - **Sign in**, shown when the status is `needs-login`. Electron opens the
    login link with `shell.openExternal`, and the link is never put in the
    window's URL or storage;
  - **Sign out**, which stops the sidecar after it logs out and deletes
    `<application directory>/tailnet/`.

  Every field and button needs `desktop_client` (#0407). Browser and tailnet
  requests see them with `editable: false`, and direct writes get 403.
- **Lifecycle.** Electron reads `tailnet_enabled` from the settings file before
  the backend starts, the way it reads `desktop_port` through
  `python -m app.serve --desktop-port`, and starts the sidecar with its credential, the state folder, the machine name
  and the backend port. It restarts the sidecar when the switch or name
  changes, stops it on quit, and restarts it with backoff if it exits
  unexpectedly. The sidecar's credential and environment never reach a
  renderer. A killed POSIX shell must not leave the sidecar running: #0427
  is the same orphan risk for the backend.
- **File switches.** `switchTo` stops the backend and starts another (#0426),
  and with the default `desktop_port` of 0 the new one listens on a different
  port. This story chooses between restarting the sidecar on each switch and
  updating its upstream port in place, and either way the sidecar answers
  requests made mid-switch with an error, not a hang. The status relay posts
  the latest status again to the new backend, so Settings is not blank after a
  switch.
- **Status path.** Electron reads the sidecar's stdout reports and relays the
  newest to the backend for Settings. This story chooses the relay: a
  window-token endpoint, or a pipe like #0403's. The System tab shows only
  `tailnet_enabled`, the status kind, and whether an auth key is configured.

## Why it matters

This is the part the user sees. Browser sign-in with nothing stored is what
makes tailnet access a switch rather than a setup task, and putting status in
Settings is how the user learns why a phone can't connect.

## What would close this

- A desktop e2e test against a test control server: turning the switch on
  shows `needs-login`; completing the login shows `connected` with the tailnet
  name; turning it off stops the sidecar process.
- With an auth key, the node connects without a login step, Settings shows
  `not configured` afterwards, and no key file remains.
- **Sign out** leaves no `<application directory>/tailnet/` folder and shows
  the switch off.
- Changing the machine name restarts the sidecar under the new name.
- After a database file switch, a tailnet request reaches the new backend on
  its new port, a request made during the switch gets an error response, and
  Settings shows the sidecar's current status without another report from it.
- A browser request and a tailnet request can't change any of these settings.
  Neither the settings API nor the System tab returns the key, the login link
  or the sidecar credential.
- [`docs/architecture.md`](../docs/architecture.md) documents the settings,
  where the node's state lives, and the sidecar's lifecycle.
