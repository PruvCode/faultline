# Handoff (2026-12-23)

Work stopped because the usage limit was reached. This is an incomplete build: roughly checkpoints 1 to 3 of 6.

## State

Exercised by hand on real runs of the demo agent (ad hoc scripts, no automated tests yet):
- `core/`, `recorder/`, `storage/`, `sdk/`: recording (sync, async, streaming, retries), SQLite store, redaction of a key in the input
- `replay/`: fixture and counterfactual modes, swallowed unmatched calls end as `invalid`, `test_cause` intervention with a control
- `divergence/`: finds the skipped eligibility check in the refund demo; v1 against v3 is `equivalent`
- `storage/transfer.py`, `integrations/otel.py`: round trips compare as `identical`
- `api/`: most GET routes, compare, replays, client-header and Host checks, through TestClient
- CLI: only `faultline doctor` has been run

Written but never run: live mode, network guard, crash recovery, spill files, prune, alembic upgrade path, partial imports,
OTel SDK exporter, `regression/`, `reporting/`, every CLI command except `doctor`, `serve`, `faultline demo`.

Left mid-edit by stopped workers, unreviewed:
- `evaluation/`, `diagnostics/`, `simulation/`, `experiments/`: code present, their tests were not written
- `datasets/`: empty, so `faultline demo` and `faultline benchmark` cannot work yet
- `web/`: does not type-check (`src/pages/Graph.tsx`, `colorMode`), no Playwright tests, never built or viewed
- `benchmarks/scenarios/`: dev and held-out modules exist; author's validation and `SCENARIOS.md` unconfirmed

Not started: pytest plugin, OpenAI/Anthropic/LangGraph/Pydantic AI/Agents SDK/MCP/Ollama/MLX/TRACE adapters, product test suite,
performance measurements, Docker, CI workflows, README and guides, threat model, wheel check, audit, final reports, private GitHub repo.

## Known defects

- `uv run mypy` reports 8 errors. `cli/experiments.py` expects `FAULT_KINDS` from `simulation` and `save_to_store` on `Dataset`.
- `cli/main.py` near line 891: `e` is reused after an `except ... as e` block.
- `python -m benchmarks.dev` stops on a dev scenario using the rule `max_cost_usd`; the evaluation rule is `max_cost`. No benchmark numbers exist.
- Divergence, seen on `ir-stale-index`: a changed retrieval result scores 1.5 (`uncertain`), so the outcome row is reported instead of the retrieval.
- The `pytest11` entry point was removed because `integrations/pytest_plugin.py` does not exist; restore it with the plugin.

## Commands

    uv sync
    uv run faultline doctor
    uv run mypy
    uv run pytest tests/unit/test_benchmark_scenarios.py
    uv run python -m benchmarks.dev --misses
    cd web && npx tsc --noEmit

## Next steps

1. Finish `datasets/` and the experiment/simulation exports; get mypy clean and run `faultline demo`.
2. Get `benchmarks.dev` running and improve the engine on dev scenarios only.
3. Write the product tests, then finish `web/` and build it with `scripts/build_web.sh`.
4. Freeze the engine, then run the held-out split once and report it as is.
5. Adapters, docs, packaging, audit, private repo.

## Decisions

- Distribution `faultline-ai`, import and CLI `faultline`. PyPI's `faultline` is a direct competitor using the same import and command
  names; the two cannot share an environment. A different import name is the only full fix and is cheapest before release.
- Trajectory alignment and first-divergence detection exist elsewhere (docs/competitive-analysis.md). Do not claim novelty.
- `events` is the source of truth; `core/fold.py` is the only code that turns events into spans.
- Counterfactual replay runs tools marked `local=True` for real and never mixes them with recorded answers, because they share state.
- An unmatched call poisons the whole replay, since agents often swallow tool errors.
- No price table is shipped. Missing cost or tokens are "not reported", never 0.
- The engine's author has not read `benchmarks/scenarios/heldout/`. Keep it that way until the engine is frozen.
- The OpenAI Agents adapter must use `set_trace_processors`; adding a processor keeps the default upload to OpenAI.
