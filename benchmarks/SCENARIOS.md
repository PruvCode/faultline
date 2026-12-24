# Benchmark scenarios

130 pairs of executions. In each pair a *baseline* and a *candidate* run the same small scripted agent on the same task,
and one thing differs. A method has to say whether the difference is a fault, and if so where it began.

| Split | Scenarios | Faulty | Harmless | Ambiguous | Outcome stated in the trace | With rules |
|---|---|---|---|---|---|---|
| dev | 66 | 38 | 25 | 3 | 29 | 11 |
| heldout | 64 | 36 | 25 | 3 | 31 | 9 |

Ten domains, each in both splits: information retrieval, customer support, scheduling, document extraction, coding
workflows, multi-agent work, memory consistency, tool execution, structured output, and error recovery.

## Labels

- **Faulty** means the candidate's result or its handling of the task is wrong by the semantics of the task. Every
  scenario checks its own final state, and a test verifies that this check agrees with the label.
- **Marker** is the step where the fault entered, for example `candidate:search_docs#1`. Where two places are equally
  defensible (the check that is missing, or the action that ran without it), both are accepted.
- **Harmless** differences include other wording, other order of independent steps, new identifiers and timestamps,
  recovered retries, and other valid paths to the same result.
- **Ambiguous** scenarios are left out of the main numbers.

A harness may use the traces and the scenario's rules. It must not use the label or the return value of `Scenario.run`.

## Splits

The algorithm may be changed while looking at `dev`. `heldout` is for reporting only: if its results are used to change
the algorithm, it is no longer held out and needs new scenarios. No sequence of steps occurs in both splits, and a test
checks that.

An edit to a scenario changes the hash of its split. Hashes of the published version (SHA-256, see `content_hash`):

- dev `9482213ad761ef8c018b74e46c52fea51a2c300547419114d34719045f51a8ea`
- heldout `79e84ea08074097ad24156d9cbe360d2ffc6ac2b7e056c11e59a06d138c09333`
