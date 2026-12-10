#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../backend"
exec uv run --frozen python ../scripts/run_tests.py backend "$@"
