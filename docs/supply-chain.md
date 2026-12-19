# Supply chain

This document is the authoritative supply-chain standard for the `midinero`
repository. Its posture is layered — pinning, then scanning, then cooldown — and
each layer is enforced in CI. See also [`architecture.md`](architecture.md) and
[`linting.md`](linting.md).

## Vulnerability scanning

Vulnerability source of record is **OSV.dev**.

- **Backend** — `uv audit` in `backend/` (exit 0 = no known advisories). This is
  the "always check for vulnerable packages" gate.
- **Committed dependency files** — `osv-scanner` v2.5.0 (a pinned release binary downloaded
  on macOS or Linux and checksum-verified against its SHA-256) scans `frontend/pnpm-lock.yaml`,
  `desktop/pnpm-lock.yaml`, `backend/uv.lock` and `sandbox/requirements.txt` (the
  vendored Pyodide packages, #0400). A scan that finds vulnerabilities exits non-zero and **hard-blocks** the
  build, unless the advisory is in the reviewed, expiring list under
  [Advisory ignores](#advisory-ignores).

### Advisory ignores

`scripts/osv-scanner.toml`, passed to every scan with `--config`, lists
advisories the gate ignores. An ignore is a reviewed, recorded decision, made
only after an assessment shows that this repo's use of the package cannot reach
the vulnerable code, and only when no fix can be reached through normal
resolution. Each entry names one advisory ID and carries a `reason` and an
`ignoreUntil` date. When that date passes, the advisory blocks again. Then either
the fix has landed and the entry is deleted, or the entry is reassessed. A unit
test fails an entry that has no reason or no expiry. Prefer bumping the package;
an ignore is for an advisory that cannot be fixed yet.

The OSV advisory ignore list is empty. The pnpm workspaces override affected
`minimatch` versions while the remaining tooling parents require older majors.
The frontend also selects a fixed `glob` release for `js-beautify`. Remove
each override when its parent ranges resolve to a patched version.

`uv audit` and `osv-scanner` are live-network gates; they are the gate itself
and are deliberately **not mocked** in tests. Unit tests cover the gate runner,
checksum verification and cooldown logic separately from these live scans.

### Local, CI and daily execution

Run `make supply-chain` from the repository root; `make check` includes it.
The shared `scripts/check_supply_chain.py` runs lockfile/hash and cooldown
checks, both frozen pnpm lockfile checks, the private import driver check,
`uv audit --locked`, the sandbox manifest check (`sandbox/fetch.py --check`),
and OSV over all four dependency files. Failures are
collected and produce a non-zero exit; a failed audit cannot be skipped by a
successful later check. Network access, uv, pnpm and Python 3 are required.

`scripts/osv-scanner.json` pins the release date and SHA-256 for macOS/Linux
on x64/ARM64. The runner enforces seven days of age and verifies cached bytes
on every invocation. Downloads are verified before execution and cached under
`${XDG_CACHE_HOME:-~/.cache}/midinero/osv-scanner`; unsupported hosts fail.

Run `make supply-chain` to audit a local checkout. The GitHub Actions
supply-chain workflow supports manual runs and audits current `main` daily
at 09:23 UTC. A clean scan is evidence only for its execution
date, which is why the daily run exists: new advisories can affect unchanged
lockfiles.

Optionally run `make install-hooks` to enable the committed pre-push hook for
this checkout. It runs the same networked gate and refuses to overwrite an
existing hooks path or pre-push hook. Existing hook users can integrate
`make supply-chain` into their own setup. Installation is never automatic.

## Checksum / hash pinning

Every lockfile is **committed** and every pinned package carries a SHA-256
checksum, which the package managers verify on install:

- `backend/uv.lock` — uv writes `sha256:` hashes per wheel/sdist natively.
  `uv sync --frozen` always verifies them, and
  [`scripts/check_lockfile.py`](../scripts/check_lockfile.py) asserts the
  lockfile is current (`uv lock --check`) and every registry package carries
  hashes.
- `frontend/pnpm-lock.yaml` and `desktop/pnpm-lock.yaml` — pnpm integrity
  hashes, verified by `pnpm install --frozen-lockfile`.

The Windows-only `tzdata` dependency is pinned in `backend/pyproject.toml` and
hash-locked in `backend/uv.lock`. Windows has no system IANA time zone database;
the desktop payload checks the wheel's fallback data during assembly (#0351).

- `backend/app/mnymoney/decoder-jars.json` — the five Java artifacts the MS
  Money decoder needs (jackcess, jackcess-encrypt, commons-lang3,
  commons-logging, bouncycastle). Each entry records its Maven coordinate and a
  SHA-256, checked against Maven Central's own published `.sha1`/`.sha256`
  for that coordinate when it is recorded.

  These are not a Python or npm package, so no package manager verifies them —
  `app/mnymoney/export.py` does, before the JVM is started and therefore before
  the user's file password is handed to what these archives contain. A mismatch
  removes the file and **fails**; it is never a warning and never a "probably
  fine" a later run silently reuses (#0213).

  `python -m app.mnymoney.build` resolves, verifies and compiles them ahead of
  time. The container image runs it during the build, so the runtime image
  carries a JRE and the prebuilt decoder and needs neither `javac` nor a route
  to Maven Central; a checkout still builds them on first use, verifying the
  same digests. To change a version: edit the coordinate, download the artifact,
  compare its SHA-256 with Maven Central's published digest, and record it.

**Rule:** lockfiles are committed, and installs are frozen
(`uv sync --frozen`, `pnpm install --frozen-lockfile`). A lockfile must never be
regenerated casually; it changes only via a deliberate dependency update. The
decoder lockfile is the same rule for the one dependency a package manager does
not own.

The optional Pyvisor compute service is deployed separately and is not a Python
or frontend package dependency. `sandbox_capabilities` reads its versioned,
Nix-built image manifest so operators can verify the commands and libraries in
the live root filesystem. Midinero's sandbox input SHA-256 values verify bytes
during transport only; they are not package provenance or semantic acceptance
records and do not replace the dependency controls above.

The chat renderer uses `marked@18.0.14` (npm package pinned exactly in
`frontend/package.json`, with its integrity hash in `frontend/pnpm-lock.yaml`).
It adds no transitive dependencies and passes the pnpm release-cooldown gate.
Generated markup passes through the DOMPurify boundary (#0345).

Report review (#0369) pins `justhtml==3.13.0`, `tree-sitter==0.26.0`,
`tree-sitter-javascript==0.25.0`, `tinycss2==1.5.1`, and its dependency
`webencodings==0.5.1`. These runtime parsers are hash-locked in `backend/uv.lock`
and under the backend cooldown like any other locked package.

The `mcp` pin supplies the official Python SDK's 2025-11-25 Streamable HTTP
and elicitation implementations for the container. It uses the SDK's 1.x
maintenance line and the ordinary backend lock, hash and cooldown gates. The
desktop uses the same backend lock and leaves the MCP route disabled. The
container smoke check exercises MCP initialization, tool listing and a read
against a disposable SQLite file. [Official Python SDK 1.x](https://github.com/modelcontextprotocol/python-sdk/tree/v1.x)

## 7-day release cooldown policy

To reduce the risk of installing a recently-compromised or malformed release, a
package whose latest version was published within the last **7 days** is not
adopted:

- **Frontend (pnpm-native)** — `frontend/pnpm-workspace.yaml` sets
  `minimumReleaseAge: 10080` (7 days in minutes). pnpm 11 reads non-auth
  settings **only** from that file or the global config, so this is the one
  place the window can live; a `minimum-release-age` line in `.npmrc` is inert
  under pnpm 11 and `frontend/.npmrc` says so rather than carrying it.

  The setting does two jobs, and together they are the whole of the frontend
  enforcement:

  | Job                   | When it runs                                        | What it does                                                                                                  |
  | --------------------- | --------------------------------------------------- | ------------------------------------------------------------------------------------------------------------- |
  | Resolution constraint | `pnpm add` / `pnpm update`                          | Refuses to resolve a version published inside the window, and picks the newest eligible one instead.          |
  | Lockfile audit        | every `pnpm install`, including `--frozen-lockfile` | Re-checks every entry of the committed `pnpm-lock.yaml` against the window and exits non-zero on a violation. |

  The second is why the frontend needs no `check_cooldown.py` equivalent: CI
  already runs `pnpm install --frozen-lockfile`, so a lockfile someone
  committed with the policy relaxed locally fails there. Its message names each
  offending package, its publish time, and the cutoff.

- **Desktop shell (pnpm-native, second project)** — `desktop/` is a
  separate pnpm project with its own `pnpm-lock.yaml`, so it carries its own
  `desktop/pnpm-workspace.yaml` with the **same** `minimumReleaseAge: 10080`.
  Electron and the packager are therefore under the same window as
  everything in `frontend/`. Two files for one policy is two values that can
  disagree, so `backend/tests/test_desktop_shell.py` fails if the numbers ever
  differ — and `desktop/pnpm-workspace.yaml` says so at the top.
- **Backend (custom gate)** — uv has no native cooldown, so
  [`scripts/check_cooldown.py`](../scripts/check_cooldown.py) reads
  `backend/uv.lock`, and for each registry package queries the index release
  feed (PyPI JSON API) for the version's upload time. Any version newer than the
  window (default **7 days**) fails CI. The date-window math, allowlist
  parsing, retry schedule, and index-client interaction are isolated and
  **unit-tested with an injected fake client** — no network — so the gate's
  logic is deterministic even though its data is not.

  It makes one request per locked package (~70 per run) against a live index, so
  it can fail for reasons that have nothing to do with the policy. Those two
  outcomes are kept apart, and the distinction is the point:

  | Outcome       | Message                                             | Meaning                                                                                              |
  | ------------- | --------------------------------------------------- | ---------------------------------------------------------------------------------------------------- |
  | Policy breach | `cooldown violation:`                               | The version really is inside the window. **Do not re-run.** Pin back, or allowlist it with a reason. |
  | Cannot decide | `cooldown lookup failed:` + `cooldown INCONCLUSIVE` | The index was unreachable after its retries, or reports no such version. Not a breach.               |

  Both exit non-zero — the gate never passes on a package it could not resolve —
  but only the first says anything about the dependency. An unreachable index is
  retried with exponential backoff (`--attempts`, default 3) before it is fatal,
  so a single blip does not fail the build.

  **A re-run is never the remedy for a `cooldown violation`.** It is the correct
  response only to `INCONCLUSIVE`, and that separation exists so the habit of
  re-running a flaky gate cannot quietly become the habit of re-running a real
  one.

**Cooldown bypass (CVE fast-track):** a `pkg==version # reason` line in
`backend/.cooldown-allowlist` exempts that exact version from the backend
cooldown. This is the documented, reviewed path for security/CVE patches that
cannot wait 7 days. Add an entry only for a reviewed reason; entries are
temporary security exceptions, not baseline dependencies. The frontend equivalent is `minimumReleaseAgeExclude` in
`frontend/pnpm-workspace.yaml` (and the corresponding desktop file) — a list of
package names exempt from the window, carrying the reason at the entry. Prefer
it to lowering `minimumReleaseAge`: it scopes the bypass to the one package
that needs it, the way `.cooldown-allowlist` does on the backend. Remove the
entry once the version has aged past the window.

The active exceptions are security remediations: certifi in the backend,
Vitest and its mocker in the frontend, and
Electron/Undici in the desktop shell. They remain fully pinned and hash-locked;
the exception changes release age only, not integrity or vulnerability scanning.

### The exact pins, and sweeping them forward

Several backend packages carry an exact `==` pin in `backend/pyproject.toml`,
holding them at **the newest release that is older than the 7-day window**. The
pin is not a ceiling on the package and not a judgement about it: a floating
range would let the resolver pull a release still inside the window, and the
committed lockfile has to pass `check_cooldown.py`.

A pin held that way is a moving target, so it has to be swept, and nothing
automates that — `check_cooldown.py` fails a version that is _too new_ and says
nothing about one that has gone stale. **Sweep the pins whenever the backend
dependencies are touched, and otherwise whenever `issues/` opens a dependency
item.** Record the sweep date in the `NOTE:` block at the top of
`[project].dependencies` so the next reader knows how old the answer is.

Measure against **the newest release older than the window**, not against the
latest release. Those differ whenever a package has shipped twice recently, and
comparing to the latest release makes a pin look blocked when an eligible target
exists (#0221).

A sweep takes only bumps that need no source change. A frontend major version
(`vite`, `typescript`, `pinia`, `vue-router`, `eslint` and the like) is its own
issue, never part of a sweep (#0219).

When a pin is deliberately held back for a reason other than cooldown, say which
reason at the pin. A comment claiming a release is "too fresh" when it is not is
worse than no comment: it reads as deliberate, so nobody re-checks it.

## Update cadence

- Dependency bumps are reviewed, generator-free, and go through the same CI
  gates (including the cooldown) as any other change.
- There is no update bot. One that is adopted (Renovate, Dependabot) must have
  a native `minimumReleaseAge` / equivalent cooldown matching this policy, and
  open PRs that still must pass `uv audit` / `osv-scanner`.

## The container image as an artifact

The image is built locally with `make image` and published to GHCR after all
CI gates pass on `main` or a version tag. Publication does not
deploy a server.

**What pins it.** The dependency trees are resolved from committed lockfiles:
`uv sync --frozen` for the backend, `pnpm install --frozen-lockfile` for the
frontend, `decoder-jars.json` for the five decoder JARs. The bundled Codex
CLI archive is pinned by release and SHA-256 in the Dockerfile (#0355). SQLite is
built from sqlite.org's `sqlite-autoconf` tarball, pinned by version, by SHA-256
for `ADD --checksum` and by the SHA3-256 sqlite.org publishes, which the build
re-checks (#0396). Bookworm's packaged SQLite (3.40.1) is not used: its
authorizer refuses curated reporting views that the pinned release allows. The
cooldown is applied to the SQLite pin by hand, as for base images. To change
it, update the three `SQLITE_*` arguments and the `ADD` checksum together. Every base image — the
Node and Python bases, and the `uv` image the builder copies its binary from —
is pinned **by digest**, not by tag, so "the same commit" is the same bytes
rather than whatever a moving tag points at today. A stale lockfile fails the
build; it never silently resolves something else.

**What it trusts.** Python in the image trusts only the locked `certifi` bundle:
`SSL_CERT_FILE` points at it and `SSL_CERT_DIR` at a deliberately empty
directory, so Debian's CA store cannot add roots the lockfile does not pin.
`scripts/check-container.sh` fails the image if the effective store differs
(#0394).

**What the cooldown does not cover.** `scripts/check_cooldown.py` reads
`backend/uv.lock` and queries PyPI; pnpm's `minimumReleaseAge` covers the
frontend tree. Neither looks at a base image, and there is no gate that does. The
7-day window is therefore applied to the Node, Python and `uv` digests **by
hand**: pin the newest build of the tag that is already older than the window,
not whatever the floating tag resolves to today, and say so in a comment at the
`FROM` line. Without that comment the pin reads as arbitrary and the next reader
"tidies" it forward into the window. The cost is explicit and accepted — a base
image pinned this way is missing whatever the releases inside the window fixed
until the next sweep moves it — and it is the same trade the backend `==` pins
make. A base-image CVE is the documented exception below, and takes the newest
digest immediately.

**What produces it.** A local `make image` (or `docker build`), or the gated
container CI job. CI pushes the exact checked image to the repository's GHCR
package using its short-lived `GITHUB_TOKEN`. Main builds publish commit-SHA
and moving `main` tags; releases publish commit-SHA and release tags plus an
offline archive. The workflow records the registry digest for operators to pin.

### The desktop runtime payload

The desktop payload reuses that assembly for something that is _shipped_
rather than run: `desktop/payload/`, built by
[`scripts/build_payload.py`](../scripts/build_payload.py). Each component is
pinned the way its neighbours are.

| Component                                           | Pinned by                                                                                                 | Cooldown                               |
| --------------------------------------------------- | --------------------------------------------------------------------------------------------------------- | -------------------------------------- |
| The Python dependency set                           | `uv export --locked --no-dev`, installed with `--require-hashes`                                          | `scripts/check_cooldown.py`, unchanged |
| The interpreter — a python-build-standalone CPython | an exact version in `desktop/runtime.json`, fetched and checksum-verified by `uv`                         | **by hand**, like a base image         |
| The JRE — a `jlink` image                           | the JDK major version _and_ the module set in `desktop/runtime.json`                                      | **by hand**, like a base image         |
| The five decoder JARs                               | `decoder-jars.json`, verified at build time                                                               | n/a: exact coordinates, digest-checked |
| The Codex CLI for owned-home sign-in                | version and platform archive SHA-256 values in `desktop/runtime.json`; Linux image hashes in `Dockerfile` | **by hand**, like a base image         |
| Electron and the packager                           | `desktop/pnpm-lock.yaml`                                                                                  | pnpm's `minimumReleaseAge`, above      |

The interpreter and the JRE sit in the same gap as a base image: no lockfile
entry, no gate that reads them. They take the same remedy — pin a build that is
already older than the window, say so where it is pinned, and sweep it forward
deliberately. `desktop/runtime.json` is that place, and
`backend/tests/test_build_payload.py` fails if the pinned interpreter drifts
from `backend/.python-version` or if the JRE's module set widens without a diff.

The owned-home device sign-in CLI (#0355) is pinned to release 0.174.0 for
macOS, Windows and Linux on supported CPU architectures. The payload builder
downloads its release archive, checks the committed SHA-256, and extracts only
the expected binary. The Dockerfile fetches the Linux archive through BuildKit
with a committed checksum, then installs that binary. A mismatched digest stops
the build. The sign-in supervisor checks the device-code prompt at runtime.
This also allows source checkouts to use an installed Codex CLI with a
compatible prompt. Update the shipped release and all platform hashes together
after the seven-day cooldown, reviewing the CLI's sign-in output contract and
the fake-CLI tests in the same change.

**A payload is built from the committed lockfile or not at all.** `uv export
--locked` fails on a `uv.lock` that is not current for `pyproject.toml`, so a
stale lockfile stops the build rather than resolving something no gate has seen;
every wheel is then hash-checked on the way in. The decoder JARs are fetched and
digest-verified during the build, not at first use, because they are handed the
password to the user's financial file — and a mismatch fails the build rather
than surfacing when somebody imports.

**Redistribution.** The bundle ships five JARs and a Java runtime, so it carries
what they require: `decoder-jars.json` records each JAR's SPDX licence, the
build extracts the texts each one ships — printing Bouncy Castle's from
`org.bouncycastle.LICENSE` in the digest-verified JAR itself — and **refuses to
produce a payload for an artifact it cannot attribute**. `jlink` copies each
module's `legal/` into the image. The result is `payload/licenses/`, with a
`THIRD-PARTY.md` index.

The desktop bundle and container carry the midinero MIT license and the
upstream license texts and source references for Codex and Pyodide. The
container also carries Deno’s license. Electron and Chromium notices ship
inside the standalone macOS app and alongside the Windows executable. Native
bundle and container smoke tests verify those files are present. Update the
source references and license texts in `licenses/` when bumping these runtimes.

**How a CVE patch reaches a published build.** The same way every other
dependency change does: bump the dependency (using the cooldown allowlist if the
patch is fresher than 7 days), let `uv audit`/`osv-scanner` go green, merge, and
rebuild. A vulnerability in a _base image_ is the one case with no lockfile entry
to bump: re-resolve the base digest for the same tag in the `Dockerfile`, which
is a reviewed one-line change with the new digest visible in the diff.

### The local Python sandbox (#0400, #0401, #0403)

The `pyodide` sandbox backend runs code on the user's machine from files that
are never resolved at run time. [`sandbox/manifest.json`](../sandbox/manifest.json)
pins each of them, and [`sandbox/fetch.py`](../sandbox/fetch.py) — run by
`make sandbox-fetch`, the Dockerfile and `scripts/build_payload.py` — downloads
exactly those bytes into `sandbox/vendor/` (gitignored) and refuses any digest
mismatch.

| Component                                                                                                             | Pinned by                                                   | Verified                                                                                              | Cooldown                                                |
| --------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------- | ----------------------------------------------------------------------------------------------------- | ------------------------------------------------------- |
| Pyodide 314.0.7 core (`pyodide.mjs`, `pyodide.asm.mjs`, `pyodide.asm.wasm`, `python_stdlib.zip`, `pyodide-lock.json`) | the npm tarball's SHA-256 and each extracted file's SHA-256 | on every fetch                                                                                        | `published_at`, checked by `fetch.py --check`           |
| The vendored wheels: numpy 2.4.6, pandas 3.0.2, python-dateutil 2.9.0.post0, pytz 2026.1.post1, six 1.17.0            | name, version, file and SHA-256 per wheel                   | against the manifest **and** the upstream `pyodide-lock.json`; every dependency must itself be pinned | with Pyodide (they are its release's builds)            |
| Deno 2.9.7 (container and checkout host only)                                                                         | the release zip's SHA-256 for macOS and Linux on x64 and arm64, and Windows x64  | on every fetch                                                                                        | `published_at`, checked by `fetch.py --check`           |

The vendored `pyodide-lock.json` is the upstream lock **trimmed to the pinned
packages**, so an import of anything else fails with "No module named" instead
of a fetch, and there is no `micropip` path to the network. `VENDORED.json`
records the digest of every vendored file, and `scripts/check_payload.py`
re-verifies them in the desktop payload. The supply-chain gate runs
`sandbox/fetch.py --check` (hash format, the seven-day cooldown for Pyodide and
Deno, and an up-to-date `sandbox/requirements.txt`) and gives that requirements
file to OSV. Sweep the pins forward by hand: a new Pyodide release brings new
wheel builds, so update the tarball, core and wheel digests together and rerun
`make sandbox-test`.

Sizes at the current pin: the vendored Pyodide set is 21.3 MB (core 13.4 MB,
wheels 7.9 MB). The container image grows by 106 MB (Deno 85 MB, Pyodide
21.3 MB); the macOS arm64 desktop bundle by 23 MB (no Deno — Electron is the
host).

## Layered posture

Cooldown is **one layer, not a substitute** for the others:

1. **Pinning** — committed lockfiles + SHA-256 hashes → a compromised public
   package cannot be swapped in silently.
2. **Scanning** — `uv audit` + `osv-scanner` → known vulnerabilities are
   discovered and block.
3. **Cooldown** — delays adoption of freshly-published releases → mitigates the
   window where a malicious or broken release is unpatched.

If one layer is bypassed (e.g. a cooldown allowlist entry), the other two
still apply. Any decision to shorten the cooldown or add an allowlist entry is a
**reviewed, recorded** decision, not a silent default.

## Windows installer compiler

`desktop/installer/toolchain.json` pins Inno Setup 6.7.3, released 2026-05-26,
and its SHA-256 from the [immutable official release](https://github.com/jrsoftware/issrc/releases/tag/is-6_7_3).
The installer builder rejects a compiler inside the seven-day cooldown, verifies
the downloaded bytes before execution, and removes a failed download. It uses
the compiler setup's documented `/PORTABLE=1` mode in a temporary directory,
without registering or replacing a developer's compiler installation. No new
npm dependency or ambient `ISCC.exe` is trusted. Updating the compiler requires
reviewing the official release, recording its digest/date, and respecting the
cooldown (#0352). Test-identity installers use `lzma2/fast` and the public
installer uses `lzma2`. The [release workflow](../.github/workflows/release.yml) stages
the unsigned installer and its SHA-256 sidecar on a draft GitHub Release.
The sidecar lets users verify the downloaded bytes against the release asset.

## Container release publishing

Linux jobs use GitHub-hosted Ubuntu. The
[native desktop workflow](../.github/workflows/native-build.yml) uses
GitHub-hosted macOS ARM64 and Windows x64 runners.
Container builds and runtime checks run in parallel with the supply-chain,
application and native gates. The registry push waits for every gate and loads
the checked image from the same workflow run. CI retains that image for 30 days
so a failed gate can be retried independently.
GitHub-owned actions use full commit SHAs. CI verifies the pinned uv archive
against its SHA-256 digest before extraction and installs the pinned pnpm
version through Corepack. Dependency locks, base-image digests and cooldown
rules remain build inputs.

A push to `main` or a version tag triggers gated Linux amd64 publication to the
repository's GHCR package. The job inspects the final image for secret-bearing
files and environment variables, verifies the production imports and bundled
CLI, then boots the entrypoint with a disposable SQLite file and checks API
health and SPA delivery. It pushes the exact tested image without rebuilding.
The draft receives a compressed Docker archive, SHA-256 sidecar and registry
digest instructions. The image publication job grants `packages: write`, and
the draft staging job grants `contents: write`. Each uses the short-lived
`GITHUB_TOKEN` and receives the artifacts from its own workflow run.
Neither publication nor a successful build deploys the application.
