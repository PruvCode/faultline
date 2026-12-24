# Contributing

Needs [uv](https://docs.astral.sh/uv/) and, for the dashboard, Node 22.

```bash
uv sync --group integrations
uv run pytest -n 4
uv run ruff check . && uv run mypy
```

Dashboard:

```bash
scripts/build_web.sh
cd web && npx playwright install chromium && npx playwright test
```

`src/faultline/api/static` is the built dashboard and is committed, so that installing from source needs no Node.
Run `uv run python scripts/gen_docs.py` after changing a command, rule or detector.

- Test behaviour, including what must not happen.
- Never change the divergence engine because of a held-out benchmark result. See [docs/benchmark.md](docs/benchmark.md).
- Do not call a comparison causal unless an intervention was run.
- Replays must not cause side effects by default.
