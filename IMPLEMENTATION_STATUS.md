# Implementation status

PASS: works and is tested here. PARTIAL: works with a stated gap. BLOCKED: could not be tried here.

## Definition of done

| # | A developer can | Status | Evidence |
|---|---|---|---|
| 1 | Install in a fresh environment | PASS | `scripts/check_wheel.sh`, independent audit |
| 2 | Run the offline demo | PASS | same |
| 3 | Record an execution | PASS | `tests/unit/test_recording.py`, audit |
| 4 | Inspect events | PASS | CLI and dashboard tests, audit |
| 5 | Re-execute against fixtures | PASS | `test_replay.py`. The audit failed this; fixed since, with a test |
| 6 | Change a configuration | PASS | `test_cli.py` |
| 7 | Compare | PASS | `test_divergence.py` |
| 8 | Locate the divergence | PASS | Right step first in 81% of held-out faults, so not always |
| 9 | Understand the evidence | PASS | Audit |
| 10 | Create a regression test | PASS | `test_cli.py`. The audit found a gap; fixed since |
| 11 | Run it in CI | PARTIAL | This project's own workflow passes. The one that `faultline init --ci` writes needs a published package, so it has not run |
| 12 | See results in the dashboard | PASS | 45 browser tests |
| 13 | Export and import | PASS | `test_storage.py`. The audit found a gap; fixed since |
| 14 | Reproduce the benchmark | PASS | Repeated runs gave the same `results.csv` |

The audit was not repeated after the fixes. The fixes are covered by tests written by the author.

## By area

| Area | Status | Gap |
|---|---|---|
| Recording SDK | PASS | |
| Storage, migrations, retention | PARTIAL | PostgreSQL untested |
| Replay: playback, fixture, counterfactual | PASS | State changed by tools is not restored |
| Replay: live | PARTIAL | Tested with local functions only |
| Comparison and cause testing | PASS | Embedding-based similarity is a hook, not included |
| Rules | PASS | |
| LLM judges | PARTIAL | Tested with scripted judges, no real model |
| 19 detectors | PASS | Settings for them are not in `faultline.yaml` |
| Faults and simulated users | PASS | Model-phrased users not tried with a real model |
| Experiments and statistics | PASS | |
| CLI | PASS | |
| Dashboard, 10 pages | PASS | Chromium only |
| Integrations, tiers 1 and 2 | PARTIAL | Hosted providers not tried live |
| Tier 3: MCP, Ollama | PASS | MCP with an in-process server |
| Tier 3: MLX, TRACE Memory | BLOCKED | Not available on this machine |
| Security and privacy | PASS | No review by a person |
| Benchmark | PASS | Labels not reviewed by a person |
| Docs, packaging | PASS | |
| Docker | PASS | Built in CI, where the demo runs in it. The dashboard was not opened from the container |
| Publication to PyPI | NOT IMPLEMENTED | Deliberate |
| Optional research (section 19) | NOT IMPLEMENTED | |
