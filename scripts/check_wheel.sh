#!/usr/bin/env bash
# Builds the wheel, installs it into a new environment and runs the offline demo there.
set -euo pipefail
cd "$(dirname "$0")/.."
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
uv build --quiet --wheel --out-dir "$work/dist"
uv venv --quiet --python 3.12 "$work/env"
uv pip install --quiet --python "$work/env/bin/python" "$work"/dist/*.whl
mkdir "$work/project" && cd "$work/project"
"$work/env/bin/faultline" init
"$work/env/bin/faultline" doctor
"$work/env/bin/faultline" demo --directory faultline_tests > demo.txt
grep -q "First meaningful divergence: check_refund_eligibility was not called" demo.txt
"$work/env/bin/faultline" compare baseline candidate --json > /dev/null
"$work/env/bin/faultline" serve --port 4499 > serve.txt 2>&1 &
server=$!
for _ in $(seq 50); do curl -fsS -o page.html http://127.0.0.1:4499/ 2>/dev/null && break; sleep 0.2; done
kill "$server"
grep -q "<title>FAULTLINE</title>" page.html
echo "The installed wheel works."
