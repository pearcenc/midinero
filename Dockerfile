# midinero — one image, one process, one port (story #0214).
#
# The whole app: the API, the built frontend, the MS Money decoder and the chat
# agent, in a single uvicorn. Everything is resolved from the committed
# lockfiles, so a stale lockfile fails the build rather than quietly resolving
# something CI never tested, and every base image is pinned by digest so "the
# same commit" means the same bytes.
#
# Build:  make image           (or: docker build -t midinero:dev .)
# Run:    see README.md § The container image
#
# MIDINERO_TEST_MODE mounts the gated /test-support router for the local
# Playwright suite. The deployment image leaves it unset.

# syntax=docker/dockerfile:1

# The release CLI signs in and refreshes only midinero's owned home (#0355).
ARG CODEX_VERSION=0.160.1
ARG TARGETARCH

# Bookworm ships SQLite 3.40.1, whose authorizer refuses curated reporting views
# that newer SQLite allows (#0396). The image builds the release the desktop and
# test environments run instead. SHA3-256 is sqlite.org's published digest.
ARG SQLITE_VERSION=3.54.1
ARG SQLITE_AUTOCONF=3540100
ARG SQLITE_SHA3_256=b6ced585c750916b1052667239a12c25a7ff34e7f06e1e6e01ecb0427657d9c4

FROM scratch AS codex-amd64
ARG CODEX_VERSION
ADD --checksum=sha256:9226581be592d18f7e7f740a352fdb63aa61e45e39f7eb9b09d3888c84bba33f \
    https://github.com/openai/codex/releases/download/rust-v${CODEX_VERSION}/codex-x86_64-unknown-linux-musl.tar.gz /codex.tar.gz

FROM scratch AS codex-arm64
ARG CODEX_VERSION
ADD --checksum=sha256:f54dc5852042445bf41da3aa31156f3cb02f52c5a1a04074de73dc5598f7e1f7 \
    https://github.com/openai/codex/releases/download/rust-v${CODEX_VERSION}/codex-aarch64-unknown-linux-musl.tar.gz /codex.tar.gz

FROM codex-${TARGETARCH} AS codex-tarball

FROM python:3.14-slim-bookworm@sha256:4c92ffcde4dd6f1ff72a24518f49fd4990b27134987dfa31a733badde66df9f8 AS codex
COPY --from=codex-tarball /codex.tar.gz /tmp/codex.tar.gz
RUN mkdir /out && tar -xzf /tmp/codex.tar.gz -C /out && \
    mv /out/codex-*-unknown-linux-musl /out/codex && chmod 0755 /out/codex

# ------------------------------------------------------------------ sqlite ---
# Built from the pinned autoconf tarball. FTS5 is off by default in this
# release and the memory index needs it; --soname=legacy gives the library the
# libsqlite3.so.0 name Python's _sqlite3 links against.
FROM python:3.14-slim-bookworm@sha256:4c92ffcde4dd6f1ff72a24518f49fd4990b27134987dfa31a733badde66df9f8 AS sqlite
ARG SQLITE_AUTOCONF
ARG SQLITE_SHA3_256
ADD --checksum=sha256:926ef8d3eab93fbf6e06011901273eec076b25594a4e1cdadd50c987f4f6d64e \
    https://www.sqlite.org/2026/sqlite-autoconf-${SQLITE_AUTOCONF}.tar.gz /tmp/sqlite.tar.gz
RUN python -c 'import hashlib, os; actual = hashlib.sha3_256(open("/tmp/sqlite.tar.gz", "rb").read()).hexdigest(); assert actual == os.environ["SQLITE_SHA3_256"], actual' && \
    apt-get update && \
    apt-get install -y --no-install-recommends gcc libc6-dev make binutils && \
    rm -rf /var/lib/apt/lists/* && \
    mkdir /tmp/sqlite-src /out && \
    tar -xzf /tmp/sqlite.tar.gz --strip-components=1 -C /tmp/sqlite-src && \
    cd /tmp/sqlite-src && \
    ./configure --prefix=/usr/local --disable-static --enable-fts5 --soname=legacy && \
    make -j"$(nproc)" install && \
    install -m 0644 "$(readlink -f /usr/local/lib/libsqlite3.so)" /out/libsqlite3.so.0 && \
    readelf -d /out/libsqlite3.so.0 | grep -q 'SONAME.*\[libsqlite3\.so\.0\]'

# ----------------------------------------------------------------- sandbox ---
# The local Python sandbox (#0397): the pinned Pyodide files and this
# architecture's pinned Deno, each downloaded and SHA-256-verified against
# sandbox/manifest.json by the same script `make sandbox-fetch` runs.
FROM python:3.14-slim-bookworm@sha256:4c92ffcde4dd6f1ff72a24518f49fd4990b27134987dfa31a733badde66df9f8 AS sandbox
ARG TARGETARCH
COPY sandbox/manifest.json sandbox/fetch.py /src/
RUN case "$TARGETARCH" in \
      amd64) asset=linux-x86_64 ;; \
      arm64) asset=linux-aarch64 ;; \
      *) echo "no pinned Deno for $TARGETARCH" >&2; exit 1 ;; \
    esac && \
    python /src/fetch.py --vendor /out --deno-asset "$asset" && \
    rm /out/pyodide/VENDORED.json /out/deno/VENDORED.json

# ---------------------------------------------------------------- frontend ---
# Node 24 (the active LTS). Pinned to the 24.18.1 build of 2026-07-30 rather
# than whatever `24-bookworm-slim` points at today, so the base image is past
# the 7-day release cooldown of docs/supply-chain.md like everything else.
FROM node:24-bookworm-slim@sha256:235600a8101ab264e117b1768e925532262668dc9b581ef1dd7d96ced463b8e7 AS frontend

WORKDIR /src
ENV CI=1

# The lockfile and the pnpm settings first, so a change to source code does not
# re-resolve dependencies. `--frozen-lockfile` is the whole point: it fails
# rather than updating pnpm-lock.yaml.
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/.npmrc frontend/pnpm-workspace.yaml ./
RUN corepack enable && corepack prepare pnpm@11.22.0 --activate && \
    pnpm install --frozen-lockfile

COPY frontend/ ./
# `pnpm build` runs vue-tsc before vite, so an image cannot be built from a
# frontend that does not typecheck.
RUN pnpm build

# ----------------------------------------------------------------- backend ---
# Python 3.14, matching backend/.python-version and requires-python. Pinned to
# the 3.14.6 build of 2026-08-05 rather than the floating tag, which is 3.14.7
# published inside the 7-day cooldown. Both stages carry the same digest: the
# venv built here is copied into the runtime, so a mismatch would be an ABI
# mismatch. Bump them together.
FROM python:3.14-slim-bookworm@sha256:4c92ffcde4dd6f1ff72a24518f49fd4990b27134987dfa31a733badde66df9f8 AS backend
ARG SQLITE_VERSION

# uv itself is pinned by digest, like everything else that decides what ends up
# in the image.
COPY --from=ghcr.io/astral-sh/uv:0.12.6@sha256:88bc6eb1ccd4b82efd0e1b530caffabddf50dc2bf612e66c14ea25b8ee8a4d3d /uv /usr/local/bin/uv

# A JDK here and a JRE in the runtime image: `javac` is a build tool, and the
# compiled dumper is an artifact (story #0213).
RUN apt-get update && \
    apt-get install -y --no-install-recommends openjdk-17-jdk-headless && \
    rm -rf /var/lib/apt/lists/*

# /usr/local/lib must precede the Debian library in the loader's search order.
# On arm64 Debian's multiarch conf sorts ahead of libc.conf, so it is named
# first explicitly (#0396); the check fails if _sqlite3 loads another build.
COPY --from=sqlite /out/libsqlite3.so.0 /usr/local/lib/libsqlite3.so.0
RUN echo /usr/local/lib > /etc/ld.so.conf.d/000-local-first.conf && ldconfig && python -c 'import os, sqlite3; assert sqlite3.sqlite_version == os.environ["SQLITE_VERSION"], sqlite3.sqlite_version; sqlite3.connect(":memory:").execute("CREATE VIRTUAL TABLE t USING fts5(x)")'

WORKDIR /app
ENV UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    MIDINERO_DECODER_DIR=/app

COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev

COPY backend/app ./app
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./alembic.ini

# Resolve, verify and compile the MS Money decoder now, so the runtime image
# needs no `javac`, no route to Maven Central, and no writable application
# directory during an import. A digest mismatch fails the build here.
# PYTHONDONTWRITEBYTECODE keeps this step from leaving __pycache__ beside the
# source: those files carry mtimes, and the image is meant to be the same for
# the same commit (#0216).
RUN PYTHONDONTWRITEBYTECODE=1 /app/.venv/bin/python -m app.mnymoney.build

# ----------------------------------------------------------------- runtime ---
FROM python:3.14-slim-bookworm@sha256:4c92ffcde4dd6f1ff72a24518f49fd4990b27134987dfa31a733badde66df9f8 AS runtime
ARG SQLITE_VERSION

RUN apt-get update && \
    apt-get install -y --no-install-recommends openjdk-17-jre-headless && \
    rm -rf /var/lib/apt/lists/* && \
    useradd --system --create-home --uid 10001 midinero && \
    mkdir -p /data /app/.empty-ca-directory && \
    chown midinero:midinero /data && chmod 0555 /app/.empty-ca-directory
COPY --from=sqlite /out/libsqlite3.so.0 /usr/local/lib/libsqlite3.so.0
RUN echo /usr/local/lib > /etc/ld.so.conf.d/000-local-first.conf && ldconfig && python -c 'import os, sqlite3; assert sqlite3.sqlite_version == os.environ["SQLITE_VERSION"], sqlite3.sqlite_version; sqlite3.connect(":memory:").execute("CREATE VIRTUAL TABLE t USING fts5(x)")'

WORKDIR /app

COPY --chmod=0444 LICENSE ./LICENSE
COPY --chmod=0555 licenses/ ./licenses/

# Only what runs: the environment, the application package, the migrations the
# entrypoint applies, the prebuilt decoder, and the built bundle. No pnpm, no
# Node, no javac, no tests, no fixtures, no .env.
COPY --chmod=0555 --from=backend /app/.venv ./.venv
COPY --chmod=0555 --from=backend /app/app ./app
COPY --chmod=0555 --from=backend /app/alembic ./alembic
COPY --chmod=0444 --from=backend /app/alembic.ini ./alembic.ini
COPY --chmod=0555 --from=backend /app/vendor ./vendor
COPY --chmod=0555 --from=backend /app/.build ./.build
COPY --chmod=0555 --from=frontend /src/dist ./static
COPY --from=codex /out/codex /usr/local/bin/codex
# The local sandbox: the harness, its vendored Pyodide, and the Deno host the
# backend spawns with no network, write, run, env, ffi or sys permission (#0401).
COPY --chmod=0555 sandbox/worker.mjs sandbox/runner.mjs sandbox/host-deno.mjs ./sandbox/
COPY --chmod=0555 --from=sandbox /out/pyodide ./sandbox/vendor/pyodide
COPY --chmod=0555 --from=sandbox /out/deno/deno /usr/local/bin/deno
COPY --chmod=0555 deploy/entrypoint.sh ./entrypoint.sh

# Explicit COPY modes keep a runner's checkout umask from hiding source from
# the app user (#0372) without an expensive recursive metadata rewrite.

ENV PATH="/app/.venv/bin:${PATH}" \
    SSL_CERT_FILE=/app/.venv/lib/python3.14/site-packages/certifi/cacert.pem \
    SSL_CERT_DIR=/app/.empty-ca-directory \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MIDINERO_STATIC_DIR=/app/static \
    MIDINERO_APP_DIR=/data \
    MIDINERO_DECODER_DIR=/app \
    MIDINERO_CODEX_CLI=/usr/local/bin/codex \
    MIDINERO_SANDBOX_DIR=/app/sandbox \
    MIDINERO_SANDBOX_DENO=/usr/local/bin/deno \
    MIDINERO_HOST=0.0.0.0 \
    MIDINERO_PORT=8000

# Python's default OpenSSL verifier (including bare urllib) uses the same
# locked, incident-remediated bundle as the application HTTP clients (#0394).

# Nothing under /app is written at runtime: the decoder is prebuilt, imports
# stage their upload and dumped CSVs in a TemporaryDirectory under /tmp, and
# bytecode writing is off. So /app can be mounted read-only.
USER midinero
EXPOSE 8000

# `curl` is not in the runtime image and is not worth adding for this. /health
# already reports database reachability (see app/main.py).
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os,urllib.request;urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('MIDINERO_PORT','8000')}/health\",timeout=4)"]

ENTRYPOINT ["/app/entrypoint.sh"]
