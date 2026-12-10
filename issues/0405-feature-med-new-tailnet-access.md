# 0405 — Reach the desktop app from the user's tailnet through a bundled tsnet sidecar

**Found:** Design discussion on 2026-10-27 about putting Tailscale into the
Electron app. Python has no mature embedded Tailscale: `libtailscale`'s Python
binding is built by hand and unversioned, and the tailscale-rs bindings
(`tailscale-py`) are pre-alpha and expose only UDP. Go's `tsnet` is the
supported way to embed a node.
**Affects:** `desktop/src/` (`backend.js`, `lifecycle.js`, `main.js`), a new
top-level `tailnet/` Go module, `backend/app/desktop_auth.py`,
`backend/app/identity.py`, `backend/app/authz.py`, `backend/app/config.py`,
`backend/app/runtime_settings.py`, `backend/app/settings_file.py`,
`backend/app/api/settings.py` (the desktop-only gate `DESKTOP_SETTINGS`),
`scripts/build_payload.py`, `scripts/check_payload.py`,
`.github/workflows/ci.yml`, the Settings UI,
[`docs/architecture.md`](../docs/architecture.md),
[`docs/supply-chain.md`](../docs/supply-chain.md),
[`docs/linting.md`](../docs/linting.md)
**Blocks:** #0406, #0407, #0408, #0409

## What happens

The desktop app can only be reached from the computer it runs on. The backend
binds `127.0.0.1` (`app/bind.py`) and, by default, refuses any request without
the per-launch token (#0389). #0307 retired the old tailnet deployment, which
put a separate `tsnsrv` proxy in front of a server.

This feature puts the tailnet inside the desktop app. A small Go program built
on `tsnet` ships in the runtime payload. Electron starts it alongside the
backend when the user turns tailnet access on. The program joins the user's
tailnet as its own machine (for example `money.<tailnet>.ts.net`) and
reverse-proxies to the loopback backend. For each request it looks up the
caller with WhoIs and supplies their identity. A phone or laptop on the same
tailnet can then use the app in a browser while the desktop app is open.

### Decisions

- **A Go sidecar, not an embedded binding.** The sidecar is its own process, so
  the Python backend gets no Go or Rust runtime, and uvicorn stays on loopback.
  `bind.py` does not change.
- **Browser sign-in by default; an auth key is optional.** The sidecar produces
  Tailscale's login link, Electron opens it in the system browser, and the user
  approves the machine. An auth key, for a tagged or pre-approved node, can be
  pasted instead. It is written to an owner-only file and deleted once the node
  has logged in. After the first login the node's state in
  `<application directory>/tailnet/` keeps it signed in. No key is kept.
- **Settings:** an on/off switch and a machine name in the app-wide settings
  file (#0425), not on the per-file `application_settings` row, so opening a
  database file can never switch tailnet exposure on (the reason the localhost
  token switch is app-wide). Also an auth key that can be written but is never
  served (reported only as `configured` or `not configured`); a live status
  line; a **Sign in** button; and a **Sign out** button that logs the node out
  and deletes its state.
  Every one of these is writable only from the authenticated Electron window,
  as #0389's localhost settings already are.
- **The backend trusts identity only from the sidecar.** The sidecar gets its
  own per-launch credential, separate from the window's token. Identity headers
  are honoured only on requests that carry that credential, and are stripped
  from every other request. A sidecar request without a login is refused, never
  treated as anonymous Admin.
- **The role map is edited from the desktop window (option a).** In a desktop
  launch, the login→role map moves to the app-wide settings file, never into a
  database file, so a file someone else made cannot grant their login Admin.
  Only the authenticated Electron window can read or write it, so the person at
  the computer stays in charge of who gets Admin. A tailnet caller, even an Admin, can never change
  roles or tailnet settings. A login missing from the map is `ReadOnly`.
- **The sidecar belongs to the shell, not to one backend.** The shell stops and
  restarts the backend on every database file switch (#0426), and with the
  default `desktop_port` of 0 the port changes each time. The sidecar's
  lifetime is the shell's, and it follows the current backend's port across
  switches (#0408 chooses how). Tailnet callers see whichever file is open, and
  while a switch is in progress they get an error response, never a hang or
  the previous file.
- **HTTPS when the tailnet allows it.** The sidecar serves `ListenTLS` on 443
  when the tailnet has HTTPS certificates enabled. Otherwise it serves plain
  HTTP on 80, which WireGuard still encrypts, and the status line says how to
  enable certificates.
- **Tailscale's own access controls decide who can connect.** The app decides
  only what a caller may do once connected.

### Non-goals

- Running when the desktop app is closed. There is no background service.
- Reaching the tailnet *from* the app (calling other tailnet services).
- Embedding Tailscale in the Python backend, or supporting the container image
  or a checkout. `tailscale serve` or a proxy in front of those remains
  unsupported, as it is today.
- Funnel or any exposure beyond the tailnet.
- Renaming the inherited `X-Tailscale-*` header names.

## Why it matters

The desktop app holds the household's finances on one computer. Reading a
balance, checking a bill or reviewing the budget from a phone currently means
walking to that computer. Tailnet access gives the user that from anywhere
without opening a port, running a server, or sending the data to a third
party: traffic goes device to device over WireGuard. Making the desktop window
the only place that can grant roles keeps that access from becoming a way to
take over the app.

## What would close this

- On a packaged macOS build, turning on tailnet access and clicking **Sign
  in** opens the Tailscale login page. After approval, the status shows the
  machine's tailnet name, and a second device on the tailnet loads the app at
  that name.
- The same works with a pasted auth key and no browser step, and the key file
  no longer exists after login.
- A tailnet user missing from the role map can read but not write. Once the
  desktop window maps them to `Admin`, they can write.
- No request through the sidecar, including one from an Admin, can read or
  write the role map or any tailnet setting. A browser or program on the same
  computer that sends `X-Tailscale-*` headers is not identified by them.
- **Sign out** removes the machine from the tailnet and deletes
  `<application directory>/tailnet/`. Turning access off stops the sidecar.
  Quitting the app stops it too.
- After **File › Open** switches to another database file, a tailnet device
  sees the new file without signing in again. A request made during the switch
  gets an error response, not a hang or data from the previous file.
- No auth key, login name or sidecar credential appears in argv, logs, API
  responses, the System tab, or anything the chat agent can read.
- The sidecar's Go dependencies are pinned, scanned and held to the cooldown
  like every other ecosystem, and CI builds and tests the sidecar.
- [`docs/architecture.md`](../docs/architecture.md),
  [`docs/supply-chain.md`](../docs/supply-chain.md) and
  [`docs/linting.md`](../docs/linting.md) describe what landed, including the
  role map's new home and the end of "no tailnet in front of the app" for
  desktop launches. Affected D2 diagrams are re-rendered.
- Every story attached here is closed.
