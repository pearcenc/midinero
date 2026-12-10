# 0406 — Build the tsnet sidecar and ship it in the runtime payload

**Found:** Design discussion for #0405.
**Affects:** a new top-level `tailnet/` Go module, `scripts/build_payload.py`,
`scripts/check_payload.py`, `desktop/runtime.json`,
`.github/workflows/ci.yml` (incl. the `macos-desktop` and `windows-desktop`
jobs), `.github/workflows/supply-chain.yml`, `scripts/check_supply_chain.py`,
`scripts/osv-scanner.toml`, `scripts/` (lockfile and cooldown gates),
[`docs/supply-chain.md`](../docs/supply-chain.md),
[`docs/linting.md`](../docs/linting.md)
**Depends on:** #0405

## What happens

No Go code exists in the repository. This story adds the sidecar as a small Go
program on `tailscale.com/tsnet`, and nothing else in the app uses it yet.

- **Inputs come from the environment and files, never argv:** the state
  folder, the machine name, the backend's loopback port, the sidecar
  credential (#0407), and an optional path to an auth-key file.
- **It joins the tailnet** with the state folder as `tsnet.Server.Dir`. If an
  auth-key file is given, the sidecar uses it and deletes the file once the
  node is logged in. Otherwise it reports Tailscale's login link.
- **It serves** `ListenTLS` on 443 when the tailnet has HTTPS certificates,
  and plain HTTP on 80 otherwise.
- **It reverse-proxies** each request to `127.0.0.1:<port>`. First it deletes
  every inbound `X-Tailscale-*` and `X-midinero-*` header. Then it resolves the
  caller with `LocalClient.WhoIs` and sets `X-Tailscale-User-LoginName`,
  `X-Tailscale-User-DisplayName`, and the sidecar credential header. A caller
  with no user login (a tagged device) gets 403 from the sidecar.
- **It reports status** as one JSON object per line on stdout:
  `starting`, `needs-login` (with the login link), `connected` (with the
  tailnet name and whether HTTPS is on), and `error` (with a message). It
  never prints a login name, auth key or credential.
- **It signs out** on request: it calls `LocalClient.Logout` and exits, and
  the caller deletes the state folder.
- **Packaging:** the payload is built host-native, separately in the
  `macos-desktop` (arm64) and `windows-desktop` (x64) CI jobs (147a4e8), and
  `scripts/build_payload.py` picks its target from `sys.platform` and
  `platform.machine()`. It builds the sidecar for the payload's own
  GOOS/GOARCH with `CGO_ENABLED=0` and `-trimpath`, and
  `scripts/check_payload.py` verifies the binary is present.
  `check_payload.py` does not yet run on Windows; that is #0430.
- **Supply chain and CI:** `go.mod` and `go.sum` are committed, the lockfile
  and cooldown gates cover Go modules, `osv-scanner` scans them, and CI runs
  `gofmt`, `go vet` and `go test` on `tailnet/`. The existing gates are
  uv- and pnpm-specific (`check_cooldown.py` reads `uv.lock`), so Go modules
  need gate coverage of their own.

## Why it matters

Every other story needs a process that joins the tailnet and forwards
requests with a trustworthy identity. Stripping the inbound headers here is
what stops a tailnet device from claiming another user's login.

## What would close this

- `go test ./...` in `tailnet/` covers the header handling with a fake WhoIs:
  inbound `X-Tailscale-*` and `X-midinero-*` headers never reach the backend;
  the identity and credential headers are set from WhoIs; a tagged caller gets
  403.
- Run against a test control server (`tstest/integration` or `testcontrol`),
  the sidecar reports `needs-login` and then `connected`, proxies a request to a
  loopback test server, and deletes the auth-key file after login.
- No secret appears in its stdout, stderr or argv.
- The payload built by the macOS arm64 and Windows x64 desktop jobs contains
  the sidecar for its own platform, and `check_payload.py` fails if it is
  missing (on Windows, once #0430 runs it there).
- CI's Go job and the Go supply-chain gates pass.
  [`docs/supply-chain.md`](../docs/supply-chain.md) and
  [`docs/linting.md`](../docs/linting.md) describe them.
