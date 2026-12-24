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


with fl.trace("refund", input=task, label="baseline") as t:
    t.output = agent(task)
    t.outcome(success=check(task))  # optional, and very useful
```

Run your program as usual. `faultline traces` lists the result and `faultline inspect baseline` shows it.

## 3. Compare

Record a second run with `label="candidate"`, then:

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

## 5. Keep it fixed

```bash
faultline promote refund-policy --baseline baseline --candidate candidate --agent support --rule outcome_success
```

```bash
faultline test
```

The test fails until the agent is fixed. `faultline init --ci` adds a GitHub Actions workflow that runs it.

A complete project is in [examples/support_agent](../examples/support_agent).
