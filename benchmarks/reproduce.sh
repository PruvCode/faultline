#!/bin/sh
# Re-creates results.json, results.csv and REPORT.md. Offline once dependencies are installed.
set -eu
cd "$(dirname "$0")/.."
uv sync --quiet
uv run pytest -q tests/unit/test_benchmark_scenarios.py
uv run python -m benchmarks.run --split all --write
