# Benchmark method

```bash
benchmarks/reproduce.sh
```

runs in about a minute, offline, and rewrites `results.json`, `results.csv` and [REPORT.md](../benchmarks/REPORT.md).

- **Data.** 130 pairs of runs in ten domains, split into `dev` and `heldout`. Labels and splits: [SCENARIOS.md](../benchmarks/SCENARIOS.md).
- **Task.** Decide whether the candidate went wrong, and name the step where it began.
- **Input.** Every method gets the same two traces and rules. None sees the label or the scenario's own verdict.
- **Measures.** Precision, recall, F1, false alarms on harmless changes, and whether the right step is ranked first or in the
  top three, with Wilson intervals. Differences between methods use exact McNemar tests with Holm's correction.
- **Baselines.** Exact equality, position by position, final output, `difflib` alignment, and rules with the stated outcome only.
  They are simple methods, not other products.

## How the held-out split was used

The engine was committed (`51fe19f`) before the held-out split was first scored, and its results have not been used to change it.
While fixing the harness, the author saw two held-out scenario ids, one shortened title and one input. The held-out mistakes in
the report are therefore still there. If someone fixes them, the split stops being held out and needs new scenarios.

An independent audit later found that `compare` could take one existing record's id for a renamed one. That was fixed in the engine. The
fault was reported from an agent outside the benchmark, and re-scoring gave the same result for every scenario.

One development scenario was edited after that commit because its token count varied between runs. Held-out scenarios are unchanged.

`uv run python -m benchmarks.dev --misses` is for work on the algorithm and never loads held-out scenarios.
