# Final report, version 0.1.0

2026-12-24. Measurements come from one Apple M5 Mac with Python 3.12. The code is in a private GitHub repository; nothing is public.

## 1. Product

FAULTLINE records AI-agent runs, finds the first step where a bad run meaningfully departs from a good one, replays runs from
recorded answers, tests the suspected cause, and turns the failure into a regression test. It runs locally and needs no key.

## 2. Architecture and layout

One Python package, one SQLite file, one local web server. See [docs/architecture.md](docs/architecture.md).

| Path | Content |
|---|---|
| `src/faultline` | SDK, recorder, storage, comparison, replay, evaluation, detectors, CLI, API |
| `web` | Dashboard source (React). The built version ships in the package |
| `benchmarks` | 130 scenarios, five baselines, results |
| `tests`, `examples`, `docs` | |

## 3. Capabilities

[IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) lists each with its status and evidence.

## 4. Install and use

```bash
uv sync
uv run faultline demo
uv run faultline compare baseline candidate
uv run faultline serve
```

The dashboard is then at http://127.0.0.1:4400.

## 5. Test results

| Check | Result |
|---|---|
| Python tests | 902 passed (657 of them are checks on the benchmark scenarios) |
| Browser tests, desktop and mobile, with accessibility checks | 45 passed, 1 skipped (a keyboard test on mobile) |
| Types and lint, Python and TypeScript | clean |
| Wheel in a new environment: demo, compare, dashboard | works |
| GitHub Actions: Linux and macOS, Python 3.12 and 3.13, browser tests, wheel, Docker image with the demo | all pass |

One test written by a helper agent was relaxed: it now checks that related scenarios stay on one side of the dev/held-out split.

## 6. Benchmark

61 labelled held-out scenarios:

| Method | Precision | Recall | F1 | False alarms | Right step first | In top 3 |
|---|---|---|---|---|---|---|
| FAULTLINE | 0.97 | 0.97 | 0.97 | 4% | 81% | 92% |
| Position by position | 0.58 | 0.97 | 0.73 | 100% | 69% | 89% |
| Basic alignment (difflib) | 0.58 | 0.97 | 0.73 | 100% | 69% | 86% |
| Exact equality | 0.58 | 0.97 | 0.73 | 100% | 0% | 0% |
| Final output only | 0.95 | 0.58 | 0.72 | 4% | 8% | 8% |
| Rules only | 1.00 | 0.56 | 0.71 | 0% | 6% | 6% |

Where FAULTLINE is worse or unproven:

- Rules alone have better precision and raise no false alarm.
- Its lead in naming the right step (81% against 69%) is not statistically significant (adjusted p = 0.44).
- It made eight held-out mistakes: one missed fault, one false alarm and six wrong steps.
- Scenarios and labels were written by an AI assistant and not reviewed by a person. Real traces will be harder.

The engine was fixed before the first held-out run. One audit fix later changed it; re-scoring gave the same result for every
scenario. [docs/benchmark.md](docs/benchmark.md) lists what the author had seen of the held-out set.

## 7. Performance

| Measurement | Value |
|---|---|
| Recorded call | 62 µs |
| Decorated call when nothing records | 0.07 µs |
| Events stored per second | 32,000 |
| Load a trace of 10,000 events | 64 ms |
| Compare two runs of 100, 1,000, 10,000 steps | 4, 38, 515 ms |
| Extra memory for the largest comparison | 60 MB |

Repeated runs on this machine varied by up to about 50%.

## 8. Security and audit findings

A separate AI agent audited the installed package. It found, and these are fixed with tests, except where noted:

- Replay could answer a request about one customer with another customer's recorded answer. **The most serious defect found.**
- Comparison could miss an agent acting on the wrong existing record.
- Files stored with `artifact()` as bytes were not masked, and were left out of exports. Cleanup could have deleted them.
- `promote` could write a test that passed on the broken agent.
- Several wrong inputs gave a traceback.
- Documented, not changed: `faultline test` runs tools for real, and concurrent steps that finish in another order show as benign
  differences.

The first CI run found that a process could fail to record when several created a new database at once. This is fixed with a test.

An earlier review found that traces held the computer's name, now a hash, and that capture settings missed trace-level content.
There has been no review by a person and no penetration test. See [docs/threat-model.md](docs/threat-model.md).

## 9. Unverified integrations

Only Ollama was tried live. OpenAI, Anthropic, LangGraph, Pydantic AI, OpenAI Agents and MCP were tested with the real libraries
against local stand-ins. MLX and TRACE Memory were not tested. See [docs/integrations.md](docs/integrations.md).

## 10. Remaining work and next milestones

1. Have people review the benchmark labels, and add traces from real agents.
2. Choose a name: `faultline` on PyPI is a competing project with the same module name.
3. Try the hosted providers live.

Limits are collected in [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md). The optional research in the brief was not started.

## 11. Reproduce

```bash
uv sync --group integrations && uv run pytest -n 4
cd web && npm ci && npx playwright install chromium && npx playwright test
scripts/check_wheel.sh
benchmarks/reproduce.sh
```
