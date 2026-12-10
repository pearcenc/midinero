#!/usr/bin/env bash
# Inspect the final filesystem and image configuration before publishing.
set -euo pipefail

image="${1:?usage: check-image-secrets.sh <image-ref>}"
files="$(docker run --rm --read-only --user 0 --entrypoint find "$image" / -xdev \
  \( -name '.env' -o -name '.env.*' -o -name '*.pw' -o -name '.moneypw' \
     -o -name '*.mny' -o -name 'auth.json' -o -path '*/.codex/*' \
     -o -path '/data/codex/*' -o -path '/data/provider_tokens/*' \) \
  -not -name '.env.example' -print)"
if [ -n "$files" ]; then
  echo 'Refusing to publish: secret-bearing files found in image.' >&2
  exit 1
fi

env_lines="$(docker image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$image")"
while IFS= read -r line; do
  [ -n "$line" ] || continue
  name="${line%%=*}"
  value="${line#*=}"
  case "$name" in
    # The Python base image records a public release-signing key ID.
    GPG_KEY) ;;
    *PASSWORD* | *SECRET* | *TOKEN* | *_KEY | *APIKEY* | MNYPW)
      echo "Refusing to publish: credential-shaped environment variable $name." >&2
      exit 1
      ;;
  esac
  if printf '%s' "$value" | grep -Eq '^[a-zA-Z][a-zA-Z0-9+.-]*://[^/@[:space:]]+:[^/@[:space:]]+@'; then
    echo "Refusing to publish: password-bearing URL in $name." >&2
    exit 1
  fi
done <<< "$env_lines"
echo 'OK: no secret-bearing files or environment in final image'
