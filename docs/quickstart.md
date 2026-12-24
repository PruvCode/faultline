# Quickstart

## 1. Set up

```bash
faultline init
```

This writes `faultline.yaml` and creates `.faultline/`, where traces are stored. Keep `.faultline/` out of version control.

## 2. Record

Decorate the functions that reach outside your agent, and open a trace around each run.

```python
import faultline as fl


@fl.tool
def find_order(order_id: str) -> dict: ...


@fl.tool(side_effect=True)
def issue_refund(order_id: str, amount: float) -> dict: ...


def support_agent(task, config):
    ...
    fl.outcome(ledger_is_correct(task))  # optional, and very useful


config = {"prompt": "v1"}
with fl.trace("refund", input=task, config=config, label="baseline") as t:
    t.output = support_agent(task, config)
```

Record `input` and `config`, because replays and regression tests start from them. Report the outcome inside the agent, so that
replays and tests report it too.

Run your program as usual. `faultline traces` lists the result and `faultline inspect baseline` shows it.

## 3. Compare

Record a second run with `config = {"prompt": "v2"}` and `label="candidate"`, then:

```bash
faultline compare baseline candidate
```

`faultline serve` shows the same comparison at http://127.0.0.1:4400/compare/baseline/candidate.

## 4. Replay and test the cause

Replay needs to call your agent, so it must be a function `agent(input, config) -> output`, registered in `faultline.yaml`:

```yaml
agents:
  support:
    target: my_app.agents:support_agent
    variables:
      prompt: {default: v1, choices: [v1, v2]}
```

```bash
faultline replay candidate --agent support
```

```bash
faultline compare baseline candidate --test-cause support
```

A replay answers every tool and model call from the recording. `--test-cause` swaps in one answer from the good run, after which the
agent may ask something new. Mark tools that are free and only touch local test data with `local=True`, and they will run for real.
Otherwise the result can be "inconclusive".

## 5. Keep it fixed

```bash
faultline promote refund-policy --baseline baseline --candidate candidate --agent support --rule outcome_success
```

```bash
faultline test
```

The test fails until the agent is fixed. It **runs your agent for real, side effects included**, so point its tools at test data. The
network is blocked, except for hosts listed under `allow_hosts` in the test. If your agent calls a hosted model, promote with
`--mode counterfactual` or `--mode fixture`, which use the recorded answers.

 `faultline init --ci` adds a GitHub Actions workflow that runs it.

A complete project is in [examples/support_agent](../examples/support_agent).
