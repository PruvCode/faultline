# Architecture

One Python package, one SQLite file and one local web server. There is no service to run besides `faultline serve`.

```
your agent ── sdk ── recorder ── storage (events, artifacts)
                │                     │
          interceptors           fold: events → spans
          (replay, faults)            │
                         divergence · evaluation · diagnostics · experiments
                                      │
                               CLI · HTTP API · dashboard
```

| Package | Responsibility |
|---|---|
| `core` | Event and report models, canonical JSON, folding events into spans |
| `sdk` | `trace`, decorators, interceptors, running an agent |
| `recorder` | Bounded queue and one writer thread. Redaction happens here, before disk |
| `storage` | SQLite through SQLAlchemy, content-addressed artifacts, import and export |
| `divergence` | Alignment and ranking of differences |
| `replay` | Fixtures, the four modes, cause testing |
| `evaluation`, `diagnostics` | Rules, optional judges, failure detectors |
| `simulation`, `experiments`, `regression` | Injected faults, statistics, CI tests |
| `integrations`, `api`, `cli`, `reporting` | Adapters and surfaces |

## Decisions

**Events are the truth.** `events` is append-only; the span and trace tables are an index that can be rebuilt from it. A crash
loses at most what was still queued, and the trace is closed as `interrupted`.

**The recorder does not slow the agent by surprise.** When the queue is full the caller waits up to a limit, after which events
are dropped and counted on the trace. A trace with lost events says so everywhere.

**Interceptors sit at every boundary call.** Replay and fault injection use the same hook as recording, so an agent needs no
special mode.

## Finding the first meaningful divergence

1. Spans become operations with canonical arguments. Volatile fields such as timestamps are ignored.
2. The two sequences are aligned: common ends are trimmed, unique identical steps become anchors, and the gaps are filled with
   Needleman-Wunsch. Above a size budget a band is used and the report says so.
3. Steps that moved are recognised. Ids that differ are mapped one to one, so a consistent renaming is no difference.
4. Each remaining difference collects signals: a broken rule (5), a changed side effect (3), a value that flows into the changed
   result (3), a skipped check, new failure or loop (2.5), a dependency (1.5), a changed decision (1), and that no earlier
   recorded step explains it (1). A total of 2.5 is meaningful, 1 is uncertain, less is benign.
5. The earliest meaningful difference that others follow from is reported as the suspected origin.

The weights are judgements tuned on the development scenarios. They are not probabilities.

**Basis.** A report states what its claim rests on: position in time, data flow, a rule, or an intervention. Only the last
comes from an experiment: the candidate is re-run with the baseline's answer at that one step, and again without the change
as a control.

## Replay

| Mode | Your code | Tools and models | Result |
|---|---|---|---|
| playback | not run | not run | the recording |
| fixture | runs | recorded answers | reproducible |
| counterfactual | runs, one thing changed | `local` ones run, the rest recorded | controlled |
| live | runs | real, within permissions | varies |

A request with no recorded answer makes the replay `invalid`, even if the agent catches the error. Matching is `canonical`
(fields such as `timestamp`, `created_at` and `nonce` are ignored; newly generated ids may differ, but an id that the recording
or the configuration already contains is never taken for a renamed one) or `strict`. Outgoing connections are blocked during replay; this
guards against accidents and is not a sandbox.

The HTTP API is described in [api.md](api.md), and the evidence behind these choices in
[research-decisions.md](research-decisions.md).
