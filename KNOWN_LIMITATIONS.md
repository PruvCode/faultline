# Known limitations

## Results

- **The first divergence is where runs part, not proven cause.** Only `--test-cause` runs an experiment.
- On held-out scenarios the right step came first in 81% of faults (95% interval 65 to 90%). The lead over a simple
  position-by-position diff (69%) is not statistically significant.
- The benchmark uses small scripted agents. An AI assistant wrote both scenarios and labels, and no person has reviewed them.
  Expect lower numbers on real traces.
- Checks are recognised partly by their names (`check_`, `verify_`, `approve_`). Unhelpful tool names weaken the result.
- Detectors are heuristics. Each lists what it misses in [docs/detectors.md](docs/detectors.md).
- LLM judges are optional and unvalidated until calibrated against your own labels.

## Replay

- Tools do not run during a replay, so state they would change in your process or database stays as it was. Agent code that reads
  such state without a recorded call can behave differently. In the benchmark 240 of 260 recorded runs completed from fixtures and
  175 matched the original in every respect; the rest are explained in the [report](benchmarks/REPORT.md).
- A call that was cancelled while recording raises a general error when replayed, not `CancelledError`.
- Exceptions come back as their own type only for built-in types and those given to `register_exception()`.
- An id that appears in only one of two runs is taken for a newly generated one, so acting on an unknown wrong id can be missed.
- Tools that ran at the same time and finished in another order are listed as benign differences.
- `faultline test` in `run` mode executes your tools for real, except for network access.
- Agents that read the clock or random numbers may ask for something the recording lacks.
- The network block covers Python sockets in this process, not subprocesses or native code. It is not a sandbox.

## Platform

- Tested on one Mac (Apple M5, Python 3.12). Linux and Python 3.13 are in the CI workflow, which has not run yet. Windows is untested.
- The Dockerfile has not been built: Docker was not available.
- PostgreSQL is not tested. SQLite is the supported store.
- Hosted OpenAI and Anthropic, MLX and TRACE Memory have not been tried live. See [docs/integrations.md](docs/integrations.md).
- The database is not encrypted, and the server has one shared token and no TLS.
- `faultline traces` and `doctor` create an empty `.faultline` directory where none exists.
- `faultline` on PyPI is another project with the same module name. The two cannot be installed together.
