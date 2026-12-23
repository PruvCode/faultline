#!/usr/bin/env bash
# Builds the dashboard and copies it into the Python package.
set -euo pipefail
cd "$(dirname "$0")/.."
(cd web && npm ci --no-audit --no-fund && npm run build)
rm -rf src/faultline/api/static
mkdir -p src/faultline/api/static
cp -R web/dist/. src/faultline/api/static/
