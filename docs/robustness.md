# Faults, simulated users, experiments and judges

A complete, runnable example is [examples/robustness.py](../examples/robustness.py).

## Faults

```bash
faultline simulate --agent support --fault timeout:find_order
```

In code, `inject_faults(Fault("timeout", "find_order"))` is a context manager. Only recorded calls inside a trace can be hit. The
kinds are listed in [detectors.md](detectors.md#injected-faults).

## Simulated users

`SimulatedUser` has an objective, facts the agent must ask for, corrections, and changes of mind. It needs no model. Success is your
own check of the final state, not of what the agent says. Pass `complete=` to let a model phrase the messages.

## Sandbox

`Sandbox` gives a run its own directory, SQLite database, clock and random numbers, with `snapshot()` and `restore()`. It keeps test
data apart. It does not contain untrusted code.

## Experiments

```bash
faultline benchmark --agent support --dataset tasks.jsonl --variant "v1:prompt=v1" --variant "v2:prompt=v2" --trials 5
```

Variants run on the same tasks. The report gives intervals and paired tests, and says "inconclusive" when the data cannot decide.
Values that were not reported are shown as missing and never counted as zero.

## Judges

```python
from faultline.evaluation.judge import Judge, calibrate

judge = Judge(complete=ask_my_model, rubric="Is the answer supported by the search results?")
calibrate(judge, labelled_runs)
verdict = judge.evaluate(bundle)
```

`complete` takes a prompt and returns text, so any model works. Quoted evidence is checked against the trace. Until `calibrate` has
compared the judge with enough of your labels, its verdicts are marked as unvalidated.
