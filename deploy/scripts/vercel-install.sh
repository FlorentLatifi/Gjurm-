#!/usr/bin/env bash
# Vercel's install step (vercel.json "installCommand"). Vercel installs the API function's Python
# packages from requirements.txt at the repository root (ADR-027, amended 2026-12-09). The file is
# written here from backend/uv.lock instead of being committed, so the lock is the only list of
# versions: Dependabot's uv updates change only the lock, and nothing can drift from it. The extra
# "vercel" is the client of its shared cache (ADR-044).
set -euo pipefail

npm ci --prefix frontend --no-audit --no-fund

# A pinned uv in a throwaway venv, so the build image's own Python stays untouched.
python3 -m venv /tmp/uv-venv
/tmp/uv-venv/bin/pip install --quiet --disable-pip-version-check "uv==0.13.11"
/tmp/uv-venv/bin/uv export --quiet --project backend --frozen --no-dev --extra vercel --no-hashes --no-emit-project \
  --output-file requirements.txt
echo "requirements.txt: $(grep -c '==' requirements.txt) packages from backend/uv.lock"
