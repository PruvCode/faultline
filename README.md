# FAULTLINE

**Find where your AI agent went wrong.**

FAULTLINE records what an agent does, compares a run that worked with one that did not, and points at the first step
where they meaningfully part. It can then replay the run without calling a model, test the suspected cause, and turn
the failure into a regression test. Everything stays on your machine.

![Comparison of two runs of a refund agent. The candidate skipped the eligibility check at step 6.](docs/images/comparison.png)

## Try it

Needs Python 3.12 or newer. No API key, account or network is used.

```bash
git clone <this repository> && cd faultline
uv sync
uv run faultline demo
uv run faultline serve
```

The demo runs a small refund agent with a scripted model, breaks its prompt, finds the skipped check, confirms the cause
by re-running with one answer swapped, and writes a test that fails until the prompt is fixed.

The package is not on PyPI yet. Its distribution name is `faultline-ai`; **a different project owns `faultline` on
PyPI**, and the two cannot be installed in the same environment because both provide a `faultline` module.

## Use it on your agent

```python
import faultline as fl


@fl.tool(side_effect=True)
def issue_refund(order_id: str, amount: float) -> dict: ...


@fl.llm(provider="openai")
def ask(model: str, messages: list) -> dict: ...


with fl.trace("refund", input=task, config=config, label="baseline") as t:
    t.output = my_agent(task, config)
    t.outcome(success=ledger_is_correct())
```

```bash
faultline compare baseline candidate
```

Next: [quickstart](docs/quickstart.md), [SDK](docs/sdk.md), [faults, experiments and judges](docs/robustness.md), and
[integrations](docs/integrations.md) for OpenAI-compatible
servers, Anthropic, LangGraph, Pydantic AI, OpenAI Agents, MCP and pytest.

## What it does

| | |
|---|---|
| **Compare** | Aligns two executions, ignores new ids, timestamps, wording and harmless reordering, and ranks what remains |
| **Replay** | Runs your agent again on recorded answers. Side effects are never repeated unless you allow them by name |
| **Test the cause** | Re-runs with one answer changed, next to a control. Only this is reported as causal evidence |
| **Diagnose** | 19 detectors for known failure patterns, each with evidence and stated limits |
| **Test in CI** | Regression tests with exit codes, JUnit and a pytest plugin |
| **Experiment** | Variants over a dataset with intervals and paired tests, and "inconclusive" when there is too little data |

## How well does it work?

On 61 labelled held-out scenarios that were not used to develop the algorithm:

| Method | Right verdict on faults (recall) | False alarms on harmless changes | Names the right step first |
|---|---|---|---|
| FAULTLINE | 97% | 4% | 81% |
| Position by position | 97% | 100% | 69% |
| Final output only | 58% | 4% | 8% |

The advantage in telling faults from harmless changes is clear (adjusted p < 0.01 against every baseline). The advantage
in naming the right step over a position-by-position diff is **not** statistically significant on this sample
(p = 0.44). The scenarios are small scripted agents written by an AI assistant and not reviewed by a person.
Every mistake is listed in the [full report](benchmarks/REPORT.md); the method is in
[docs/benchmark.md](docs/benchmark.md).

## What it does not do

- It does not prove causes by comparing traces. Without `--test-cause`, a result is a suspicion with stated evidence.
- It sees only what you record. An unrecorded call can be neither compared nor replayed.
- Redaction recognises common secrets, not all of them. Read [the threat model](docs/threat-model.md) before sharing traces.
- It is a first release (0.1.0). See [known limitations](KNOWN_LIMITATIONS.md).

Similar tools exist, among them offtrack, shadow-diff, retrace-ai and stepfork. The
[comparison](docs/competitive-analysis.md) says what each does.

Licence: [Apache-2.0](LICENSE). Contributing: [CONTRIBUTING.md](CONTRIBUTING.md). Security: [SECURITY.md](SECURITY.md).
