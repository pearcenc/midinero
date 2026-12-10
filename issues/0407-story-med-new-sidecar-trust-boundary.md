# 0407 — Trust identity headers only from the sidecar's credential

**Found:** Design discussion for #0405.
**Affects:** `backend/app/desktop_auth.py`, `backend/app/authz.py`,
`backend/app/identity.py`, `backend/app/config.py`,
`backend/app/api/settings.py` (`DESKTOP_SETTINGS`), `backend/app/main.py`
(middleware order), `desktop/src/main.js` (`desktopToken` and the backend's
environment),
[`docs/architecture.md`](../docs/architecture.md) § *Desktop localhost access*
and § *Identity headers are kept, and unadvertised*
**Depends on:** #0405

## What happens

Today, a desktop request that passes the #0389 token gate is identified by any
`X-Tailscale-*` headers it carries. Nothing distinguishes a header set by a
trusted proxy from one typed by another program on the computer. When tokenless
access is on, such a program needs no token at all. That was harmless while
nothing proxied the desktop app. With #0406 in front of it, the headers must
mean "the sidecar checked this caller".

- **A second per-launch credential.** Electron generates a separate 256-bit
  value for the sidecar and passes it to the backend as
  `MIDINERO_TAILNET_TOKEN` and to the sidecar in its environment. The sidecar
  sends it in `X-midinero-Tailnet-Token`. It is never stored, logged, placed in a
  URL, or returned by the API, the same as the desktop token. Like
  `desktopToken`, it is generated once per shell launch and reused for every
  backend the shell starts across file switches (#0426).
- **Three kinds of desktop request.** `DesktopAuthMiddleware` marks each
  request as exactly one of:
  - `desktop_client`: carries the window token;
  - `tailnet_client`: carries the sidecar credential;
  - neither: refused by the existing gate, or allowed when tokenless access
    is on.

  The token gate accepts either credential. A request carrying both is
  refused.
- **Identity headers count only on `tailnet_client` requests.** In a desktop
  launch they are removed from every other request before identity is
  resolved. A `tailnet_client` request without a login gets 403 and is never
  anonymous Admin.
- **Tailnet requests cannot change desktop-only settings.** Every setting that
  #0389 already limits to the desktop window keeps requiring
  `desktop_client`, and a `tailnet_client` is never one. #0408 and #0409 add
  their settings to the same rule.
- Checkout and container launches keep their current identity contract.

## Why it matters

The role map (#0409) gives some tailnet users Admin. That is only safe if a
login header cannot be forged. Without this story, any local program, or any
tailnet device whose headers the sidecar failed to strip, could claim to be
an Admin.

## What would close this

- Middleware tests cover a desktop launch with both tokens:
  - window token plus identity headers → anonymous (headers ignored);
  - no token, with tokenless access on, plus identity headers → anonymous;
  - sidecar credential plus a mapped login → that login's role;
  - sidecar credential with no login → 403;
  - both tokens → 403;
  - a wrong sidecar credential → 403.
- A request with the sidecar credential and an Admin login is refused when it
  writes `desktop_token_required` or `desktop_port`.
- A desktop launch where `MIDINERO_TAILNET_TOKEN` is set but too short fails at
  boot, as a short desktop token does.
- [`docs/architecture.md`](../docs/architecture.md) describes the second
  credential and where identity headers are trusted.
