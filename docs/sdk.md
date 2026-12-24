# Python SDK

Without an active trace a decorated function costs about 0.1 µs extra. An error inside FAULTLINE is logged and does not reach
your code, except in strict mode and during replay or fault injection, where carrying on could run a real side effect.

## Traces

`trace(name, input=, config=, label=, tags=, metadata=, session_id=)` works with `with` and `async with`. Set `t.output`, and call
`t.outcome(success, detail)` with your own judgement of the result. An exception that escapes marks the run as failed.
A process that is killed leaves an `interrupted` trace with everything written up to then.

## Decorators

| Decorator | For | Replayed |
|---|---|---|
| `@tool` | Calls to the outside | yes |
| `@llm` | Model requests; reads `usage` from the result and `model` from the arguments | yes |
| `@retrieval` | Searches and lookups | yes |
| `@agent`, `@task` | Your own orchestration, as nesting levels | runs again |

All work on sync and async functions and generators. Options:

- `side_effect=True`: the call changes something. Replay never runs it for real without explicit permission.
- `local=True`: free and self-contained, so a counterfactual replay may run it for a new request. FAULTLINE cannot verify this.
- `retries=`, `retry_on=`, `backoff=`: each attempt is recorded.
- `rebuild=`: a function that turns recorded JSON back into your type. Results annotated with Pydantic models, dataclasses or
  standard types are rebuilt without it.

Inside an agent, `outcome(success, detail)` judges the current run. `call(kind, name, fn, *args)` records a function you do not own.

## Other calls

`record_state(name, value)` stores a snapshot, for example the final contents of a table, that rules can check.
`handoff(a, b, payload)`, `memory_read`, `memory_write`, `artifact(name, data)` (text is redacted, binary is not) and `prompt_version("v3")` add detail.
Threads need `in_context(fn)` to stay in the trace; asyncio tasks do not.

## Settings

Order of precedence: `configure(...)`, then environment variables, then the nearest `faultline.yaml`.

| Variable | Meaning |
|---|---|
| `FAULTLINE_ENABLED=0` | Record nothing |
| `FAULTLINE_HOME`, `FAULTLINE_PROJECT` | Where to store, and under which project |
| `FAULTLINE_STRICT=1` | Raise FAULTLINE's own errors |
| `FAULTLINE_AUTO_TRACE=1` | Start a trace at each outermost `@task` or `@agent` |

An invalid `faultline.yaml` turns recording off with a warning, because its privacy settings cannot be honoured.

## Comparing and replaying in code

```python
from faultline import compare, evaluate, replay
from faultline.sdk.runner import run_agent

good = run_agent(agent, task, {"prompt": "v1"})
bad = run_agent(agent, task, {"prompt": "v2"})
report = compare(good.bundle, bad.bundle, rules=["outcome_success"])
again = replay(bad.bundle, agent, mode="fixture")
```
