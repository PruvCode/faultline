"""The four execution modes.

================  ======================  ==========================  =============
mode              orchestration code      model and tool calls        guarantee
================  ======================  ==========================  =============
playback          not run                 not run                     recorded
fixture           run                     recorded answers only       reproducible
counterfactual    run, one thing changed  ``local`` run, rest recorded  controlled
live              run                     real, within permissions    stochastic
================  ======================  ==========================  =============
"""

from __future__ import annotations

import contextlib
import fnmatch
import os
import random
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core.errors import (
    ConfigError,
    FixtureFidelityError,
    LimitExceededError,
    PermissionDeniedError,
    RecordedCallError,
    ReplayError,
    SideEffectBlockedError,
)  # fmt: skip
from ..core.models import Event, SpanKind, Status, TraceBundle
from ..core.reports import CallMatch, ReplayMode, ReplayRun
from ..core.values import snapshot
from ..sdk.context import BoundaryCall, Substitute
from ..sdk.runner import AgentFn, run_agent
from ..sdk.runtime import runtime
from ..security.network import restrict_network
from ..security.redaction import contains_redaction
from .fixtures import FixtureSet, MatchPolicy, as_substitute, is_redacted

if TYPE_CHECKING:
    from ..storage.store import Store


@dataclass(frozen=True)
class Override:
    """Answer the nth call to ``name`` with ``value`` (or raise ``error``)."""

    name: str
    value: Any = None
    call: int | None = None
    """1-based; None means every call."""
    error: BaseException | None = None
    kind: SpanKind | None = None


@dataclass(frozen=True)
class Permissions:
    """What a replay may do for real. Nothing, unless stated."""

    tools: tuple[str, ...] = ()
    """Tool, retrieval and memory names (globs) that may run."""
    side_effects: tuple[str, ...] = ()
    """Side-effecting tools need to be listed here as well."""
    models: bool = False
    hosts: tuple[str, ...] = ()
    max_calls: int = 50
    max_cost_usd: float | None = None
    max_seconds: float = 300.0


@dataclass
class ReplayResult:
    run: ReplayRun
    bundle: TraceBundle | None = None
    events: list[Event] = field(default_factory=list)


class _Session:
    """Answers every boundary call of one replay."""

    def __init__(
        self,
        mode: ReplayMode,
        fixtures: FixtureSet | None,
        overrides: Sequence[Override],
        permissions: Permissions | None,
    ) -> None:
        self.mode, self.fixtures, self.overrides, self.permissions = mode, fixtures, overrides, permissions
        self.matches: list[CallMatch] = []
        self.reasons: list[str] = []
        self.failure: ReplayError | LimitExceededError | None = None
        self.counts: Counter[tuple[str, str]] = Counter()
        self.live_calls = 0
        self.live_models = False
        self.cost = 0.0
        self.deadline = time.monotonic() + (permissions.max_seconds if permissions else 3600)
        self.lock = threading.RLock()

    def before(self, call: BoundaryCall) -> Substitute | None:
        with self.lock:
            if self.failure is not None:
                # Agents often catch tool errors and carry on. Once a call could
                # not be answered, nothing after it means anything.
                raise self.failure
            if time.monotonic() > self.deadline:
                self._fail(call, LimitExceededError("The replay exceeded its time limit."))
            self.counts[(call.kind, call.name)] += 1
            nth = self.counts[(call.kind, call.name)]
            for o in self.overrides:
                if o.name == call.name and o.call in (None, nth) and o.kind in (None, call.kind):
                    self._note(call, "override")
                    return Substitute(
                        value=snapshot(o.value)[0], error=o.error, provenance={"replay_source": "override"}
                    )
            if self.mode is ReplayMode.LIVE:
                self._live(call)
                return None
            assert self.fixtures is not None
            m = self.fixtures.match(call)
            if self.mode is ReplayMode.COUNTERFACTUAL and call.local:
                # Local tools share state with each other. Answering some from
                # the recording and running others would mix two histories.
                self._note(call, "live", m.fixture.span.span_id if m else None, "declared local")
                return None
            if m:
                s = m.fixture.span
                self._note(call, m.how, s.span_id, m.note)
                if m.note:
                    self._reason(f"{call.name}: {m.note}")
                if is_redacted(s):
                    self._reason(f"{call.name}: the recorded response contains redacted values")
                sub = as_substitute(s, call, m.how)
                if isinstance(sub.error, RecordedCallError):
                    self._reason(
                        f"{call.name}: {sub.error.type_name} is raised as RecordedCallError; register_exception() restores its type"
                    )
                return sub
            if self.mode is ReplayMode.COUNTERFACTUAL and self.permissions is not None:
                self._live(call)
                return None
            self._fail(call, self.fixtures.unmatched(call), "unmatched")
        raise AssertionError("unreachable")

    def after(self, call: BoundaryCall, result: Any) -> Any:
        if call.kind is SpanKind.LLM and self.permissions and self.permissions.max_cost_usd is not None:
            from ..sdk.usage import estimate_cost, extract_usage

            cost = estimate_cost(
                (call.model or {}).get("model"), extract_usage(snapshot(result)[0]), runtime.pricing
            )
            with self.lock:
                if cost.usd is None:
                    self.failure = LimitExceededError(
                        f"A cost limit is set but the cost of {call.name!r} is unknown.",
                        hint="Add the model to `pricing` in faultline.yaml, or remove the limit.",
                    )
                else:
                    self.cost += cost.usd
                    if self.cost > self.permissions.max_cost_usd:
                        self.failure = LimitExceededError(
                            f"Estimated cost ${self.cost:.4f} exceeded the ${self.permissions.max_cost_usd} limit."
                        )
        return result

    def _live(self, call: BoundaryCall) -> None:
        p = self.permissions or Permissions()
        allowed = lambda pats: any(fnmatch.fnmatchcase(call.name, g) for g in pats)  # noqa: E731
        if call.kind is SpanKind.LLM:
            if not (p.models or call.local):
                self._fail(
                    call,
                    PermissionDeniedError(f"Live model calls are not permitted ({call.name})."),
                    "blocked",
                )
        elif call.side_effect and not allowed(p.side_effects):
            self._fail(call, SideEffectBlockedError(
                f"{call.name!r} has side effects and is not permitted to run.",
                hint=f"To repeat it on purpose, allow it by name: --allow-side-effect {call.name}",
            ), "blocked")  # fmt: skip
        elif not call.side_effect and not (allowed(p.tools) or call.local):
            self._fail(
                call,
                PermissionDeniedError(
                    f"Tool {call.name!r} is not permitted to run live.", hint=f"--allow-tool {call.name}"
                ),
                "blocked",
            )
        if self.live_calls >= p.max_calls:
            self._fail(
                call,
                LimitExceededError(f"The replay reached its limit of {p.max_calls} live calls."),
                "blocked",
            )
        self.live_calls += 1
        self.live_models |= call.kind is SpanKind.LLM and not call.local
        self._note(call, "live")

    def _note(
        self, call: BoundaryCall, how: Any, fixture: str | None = None, note: str | None = None
    ) -> None:
        self.matches.append(
            CallMatch(
                span_id=call.span_id,
                name=call.name,
                kind=call.kind,
                how=how,
                fixture_span_id=fixture,
                note=note,
            )
        )

    def _reason(self, text: str) -> None:
        if text not in self.reasons:
            self.reasons.append(text)

    def _fail(self, call: BoundaryCall, error: Any, how: str | None = None) -> None:
        self.failure = error
        if how:
            self._note(call, how, note=error.message)
        raise error


def replay(
    source: TraceBundle | str, agent: AgentFn | None = None, *, mode: ReplayMode | str = ReplayMode.FIXTURE,
    changes: Mapping[str, Any] | None = None, config: Mapping[str, Any] | None = None,
    overrides: Sequence[Override] | Mapping[str, Any] = (), match: MatchPolicy | None = None,
    permissions: Permissions | None = None, seed: int | None = None, store: Store | None = None, save: bool = False,
    label: str | None = None,
) -> ReplayResult:  # fmt: skip
    """Run an execution again.

    ``agent(input, config)`` receives the recorded input and configuration.
    ``changes`` and ``overrides`` are only accepted where something may change:
    in counterfactual and live mode.
    """
    mode = ReplayMode(mode)
    if isinstance(source, str) or save:
        if store is None:
            runtime.flush()
            store = runtime.store
    bundle = store.load(source) if store and isinstance(source, str) else source
    assert isinstance(bundle, TraceBundle)
    ovr = (
        [Override(k, v) for k, v in overrides.items()] if isinstance(overrides, Mapping) else list(overrides)
    )

    if mode is ReplayMode.PLAYBACK:
        result = _playback(bundle)
    else:
        if agent is None:
            raise ConfigError(f"{mode.value} replay re-executes code, so it needs an agent function.")
        if mode is ReplayMode.FIXTURE and (changes or ovr):
            raise ConfigError(
                "Fixture replay changes nothing. Use mode='counterfactual' to change variables."
            )
        if mode is ReplayMode.COUNTERFACTUAL and not (changes or ovr):
            raise ConfigError("A counterfactual replay needs at least one change or override.")
        if mode is ReplayMode.LIVE and permissions is None:
            raise PermissionDeniedError(
                "Live mode needs explicit permissions.",
                hint="Pass Permissions(...), or --live with --allow-* on the command line.",
            )
        recorded = bundle.trace.metadata.get("config")
        base = dict(config) if config is not None else dict(recorded) if isinstance(recorded, dict) else {}
        result = _execute(
            bundle,
            agent,
            mode,
            base,
            dict(changes or {}),
            ovr,
            match or MatchPolicy(),
            permissions,
            seed,
            label,
        )
    if save:
        assert store is not None
        if result.bundle is not None and mode is not ReplayMode.PLAYBACK:
            store.save_events(result.events)
        source_known = isinstance(source, str) or _stored(store, bundle.trace.trace_id)
        if source_known:
            result.run.id = store.save_document(
                "replay_runs", result.run, trace_id=bundle.trace.trace_id, result_trace_id=result.run.result_trace_id,
                mode=mode.value, status=result.run.status,
            )  # fmt: skip
    return result


def _stored(store: Store, trace_id: str) -> bool:
    from ..core.errors import NotFoundError

    try:
        store.resolve(trace_id)
    except NotFoundError:
        return False
    return True


def _playback(b: TraceBundle) -> ReplayResult:
    reasons = [*b.problems]
    if b.trace.status in (Status.INTERRUPTED, Status.RUNNING):
        reasons.append("The recording stops before the execution finished.")
    if b.trace.dropped_events:
        reasons.append(f"{b.trace.dropped_events} events were dropped while recording.")
    run = ReplayRun(
        mode=ReplayMode.PLAYBACK, source_trace_id=b.trace.trace_id, status="completed", guarantee="recorded",
        comparability="degraded" if reasons else "comparable", reasons=reasons, output=b.trace.output,
        duration_ms=b.trace.duration_ms or 0.0,
        matches=[CallMatch(span_id=s.span_id, name=s.name, kind=s.kind, how="exact", fixture_span_id=s.span_id) for s in b.spans if s.is_boundary],
    )  # fmt: skip
    return ReplayResult(run, b)


def _execute(
    bundle: TraceBundle, agent: AgentFn, mode: ReplayMode, base: dict[str, Any], changes: dict[str, Any],
    overrides: list[Override], match: MatchPolicy, permissions: Permissions | None, seed: int | None, label: str | None,
) -> ReplayResult:  # fmt: skip
    policy = runtime.policy
    fixtures = FixtureSet(bundle, match, policy, [base, changes]) if mode is not ReplayMode.LIVE else None
    session = _Session(mode, fixtures, overrides, permissions)
    if contains_redaction(bundle.trace.input) or contains_redaction(base):
        session._reason("the recorded task input or configuration contains redacted values")
    hosts = permissions.hosts if permissions else ()
    started = time.perf_counter()
    with _seeded(seed), restrict_network(hosts), _workdir(mode is ReplayMode.LIVE):
        run = run_agent(
            agent, bundle.trace.input, {**base, **changes}, name=bundle.trace.name, label=label, interceptors=[session],
            timeout=permissions.max_seconds if permissions else None, policy=policy, replay_of=bundle.trace.trace_id,
            metadata={"replay_mode": mode.value, "changes": changes}, tags=["replay"],
        )  # fmt: skip
    failure = session.failure or (
        run.error if isinstance(run.error, FixtureFidelityError | PermissionDeniedError) else None
    )
    status: Any = "completed"
    reasons = session.reasons
    if isinstance(failure, LimitExceededError) or isinstance(run.error, TimeoutError):
        status = "limit_exceeded"
    elif failure is not None:
        status = "invalid"
    elif run.error is not None:
        status = "agent_error"
    unused = [s.span_id for s in fixtures.unused()] if fixtures else []
    if failure is not None:
        comparability: Any = "incomparable"
        reasons.insert(0, getattr(failure, "message", str(failure)))
    elif session.live_models or mode is ReplayMode.LIVE:
        comparability = "degraded"
        reasons.append("Live model or tool calls ran, so a difference may be chance; repeat the run to tell.")
    else:
        comparability = "degraded" if reasons else "comparable"
    if unused and mode is ReplayMode.FIXTURE:
        names = Counter(s.name for s in fixtures.unused()) if fixtures else {}
        reasons.append(
            "Recorded calls that were not made: "
            + ", ".join(f"{n} x{k}" if k > 1 else n for n, k in names.items())
        )
    if (
        mode is ReplayMode.COUNTERFACTUAL
        and failure is None
        and changes
        and not unused
        and all(m.fixture_span_id for m in session.matches)
    ):
        reasons.append(
            "No request changed in a way that matters. The agent may not use " + ", ".join(changes) + "."
        )
    guarantee: Any = {
        ReplayMode.FIXTURE: "reproducible_orchestration",
        ReplayMode.COUNTERFACTUAL: "controlled",
    }.get(mode, "stochastic")
    if session.live_models:
        guarantee = "stochastic"
    result = ReplayRun(
        mode=mode, source_trace_id=bundle.trace.trace_id, result_trace_id=run.bundle.trace.trace_id, status=status,
        comparability=comparability, guarantee=guarantee, reasons=reasons,
        changes={**changes, **{f"response of {o.name}" + (f" (call {o.call})" if o.call else ""): snapshot(o.value)[0] for o in overrides}},
        matches=session.matches, unused_fixtures=unused, output=policy.clean(snapshot(run.output)[0]),
        error=policy.text(f"{type(run.error).__name__}: {run.error}") if run.error else None,
        duration_ms=(time.perf_counter() - started) * 1e3,
    )  # fmt: skip
    return ReplayResult(result, run.bundle, run.events)


@contextlib.contextmanager
def _seeded(seed: int | None) -> Iterator[None]:
    """Seed the global generator for the replay only, then put it back."""
    if seed is None:
        yield
        return
    state = random.getstate()
    random.seed(seed)
    try:
        yield
    finally:
        random.setstate(state)


@contextlib.contextmanager
def _workdir(isolate: bool) -> Iterator[None]:
    if not isolate:
        yield
        return
    cwd = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="faultline-live-") as d:
        os.chdir(d)
        try:
            yield
        finally:
            os.chdir(cwd)
