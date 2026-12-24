"""Controlled faults: in tool and model calls, and in recorded event streams."""

from __future__ import annotations

import copy
import random
import threading
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Literal, get_args

from ..core.canonical import dumps
from ..core.errors import ConfigError
from ..core.models import Event, EventType, SpanKind
from ..core.values import snapshot
from ..evaluation.engine import suggest
from ..evaluation.spans import matches
from ..sdk.context import BoundaryCall, Substitute, interceptors_var, trace_var

FaultKind = Literal[
    "timeout", "rate_limit", "provider_outage", "missing_permission", "interrupt",
    "empty_result", "partial_result", "malformed_json", "conflicting_result", "duplicate_result", "stale_result",
    "custom",
]  # fmt: skip

#: Kinds that need no extra argument. "custom" takes a callable, so it is Python only.
FAULT_KINDS: tuple[str, ...] = tuple(k for k in get_args(FaultKind) if k != "custom")


class InjectedTimeout(TimeoutError):
    """The dependency did not answer in time."""


class InjectedRateLimit(Exception):  # noqa: N818
    status_code = 429


class InjectedOutage(ConnectionError):  # noqa: N818
    status_code = 503


class InjectedPermissionDenied(PermissionError):  # noqa: N818
    status_code = 403


class SimulatedInterrupt(BaseException):  # noqa: N818
    """The process was killed in the middle of a step.

    Derives from BaseException, like KeyboardInterrupt: agents often wrap steps
    in ``except Exception``, and retry logic does too. A real kill is not
    swallowed by such code, so the simulated one must not be either.
    """


_ERRORS: dict[str, Callable[[str], BaseException]] = {
    "timeout": lambda name: InjectedTimeout(f"{name} timed out (injected)"),
    "rate_limit": lambda name: InjectedRateLimit(f"{name} is rate limited (injected)"),
    "provider_outage": lambda name: InjectedOutage(f"{name} is unavailable (injected)"),
    "missing_permission": lambda name: InjectedPermissionDenied(f"permission denied for {name} (injected)"),
    "interrupt": lambda name: SimulatedInterrupt(f"interrupted during {name} (injected)"),
}
_UNSET: Any = object()


@dataclass(frozen=True)
class Fault:
    """What goes wrong, where and when.

    ``on_calls`` counts calls that match ``target``, starting at 1; a retry is a
    new call. Without ``on_calls``, ``times`` or ``probability`` the fault hits the
    first matching call only (``stale_result``: the second, since the first call
    has nothing older to return).
    """

    kind: FaultKind
    target: str = "*"
    on_calls: tuple[int, ...] | None = None
    times: int | None = None
    """At most this many injections."""
    probability: float = 1.0
    """Chance per eligible call, drawn from the seed of ``inject_faults``."""
    error: BaseException | Callable[[], BaseException] | None = None
    """Raise this instead of the built-in error, e.g. your provider's own class."""
    value: Any = field(default=_UNSET, repr=False)
    """``custom``: the result. ``conflicting_result``: fields to overwrite."""
    span_kinds: tuple[SpanKind, ...] = ()
    """Limit the fault to these kinds of calls, e.g. ``(SpanKind.LLM,)``."""

    def __post_init__(self) -> None:
        if self.kind not in get_args(FaultKind):
            raise ConfigError(
                f"Unknown fault kind {self.kind!r}", hint=suggest(str(self.kind), get_args(FaultKind))
            )
        if not 0 <= self.probability <= 1:
            raise ConfigError("Fault probability must be between 0 and 1")
        if self.on_calls is not None and (not self.on_calls or min(self.on_calls) < 1):
            raise ConfigError("on_calls counts from 1")
        if self.kind == "custom" and self.value is _UNSET and self.error is None:
            raise ConfigError("A custom fault needs value= or error=")

    @property
    def calls(self) -> tuple[int, ...] | None:
        """The eligible call numbers; None means every matching call."""
        if self.on_calls is not None or self.times is not None or self.probability < 1:
            return self.on_calls
        return (2,) if self.kind == "stale_result" else (1,)


@dataclass(frozen=True)
class InjectedFault:
    kind: FaultKind
    name: str
    call_number: int
    span_id: str


class FaultInjector:
    """An interceptor. ``injected`` lists the faults that really took place."""

    def __init__(self, faults: Sequence[Fault], seed: int) -> None:
        self.faults = faults
        self.injected: list[InjectedFault] = []
        self._lock = threading.Lock()
        self._rng = [random.Random(f"{seed}:{i}") for i in range(len(faults))]  # noqa: S311
        self._seen = [0] * len(faults)
        self._done = [0] * len(faults)
        self._pending: dict[str, tuple[Fault, int]] = {}
        self._history: dict[str, list[Any]] = defaultdict(list)

    def before(self, call: BoundaryCall) -> Substitute | None:
        with self._lock:
            chosen = self._choose(call)
            if chosen is None:
                return None
            fault, number = chosen
            if fault.error is not None:
                error = fault.error() if callable(fault.error) else fault.error
                return self._substitute(call, fault, number, error=error)
            if fault.kind in _ERRORS:
                return self._substitute(call, fault, number, error=_ERRORS[fault.kind](call.name))
            if fault.kind == "custom":
                return self._substitute(call, fault, number, value=copy.deepcopy(fault.value))
            if fault.kind == "stale_result":
                past = self._history[_request(call)] or self._history[call.name]
                if not past:
                    return None
                return self._substitute(call, fault, number, value=copy.deepcopy(past[0]))
            # The remaining kinds distort the real result, so the call must run.
            self._pending[call.span_id] = fault, number
            return None

    def after(self, call: BoundaryCall, result: Any) -> Any:
        with self._lock:
            chosen = self._pending.pop(call.span_id, None)
            if chosen is None:
                if any(f.kind == "stale_result" and _applies(f, call) for f in self.faults):
                    for key in (_request(call), call.name):
                        self._history[key].append(copy.deepcopy(result))
                return result
            fault, number = chosen
            self._note(call, fault, number)
            return _DISTORT[fault.kind](result, fault)

    def _choose(self, call: BoundaryCall) -> tuple[Fault, int] | None:
        chosen = None
        for i, f in enumerate(self.faults):
            if not _applies(f, call):
                continue
            self._seen[i] += 1
            number = self._seen[i]
            eligible = (f.calls is None or number in f.calls) and (f.times is None or self._done[i] < f.times)
            # Draw for every eligible call, so that one fault firing does not
            # shift the random sequence of another.
            if eligible and self._rng[i].random() < f.probability and chosen is None:
                self._done[i] += 1
                chosen = f, number
        return chosen

    def _substitute(self, call: BoundaryCall, fault: Fault, number: int, **outcome: Any) -> Substitute:
        self._note(call, fault, number)
        return Substitute(raw=True, provenance={"injected_fault": fault.kind}, **outcome)

    def _note(self, call: BoundaryCall, fault: Fault, number: int) -> None:
        self.injected.append(InjectedFault(fault.kind, call.name, number, call.span_id))
        if active := trace_var.get():
            data = {"name": "injected_fault", "data": {"kind": fault.kind, "call_number": number}}
            active.emit(EventType.SPAN_EVENT, data, call.span_id)


def _applies(fault: Fault, call: BoundaryCall) -> bool:
    return matches(call.name, fault.target) and (not fault.span_kinds or call.kind in fault.span_kinds)


def _request(call: BoundaryCall) -> str:
    return dumps([call.name, call.inputs])


@contextmanager
def inject_faults(*faults: Fault, seed: int = 0) -> Iterator[FaultInjector]:
    """Make recorded calls fail in chosen ways inside the block.

    Only decorated or ``call``-ed functions can be hit, and only while a trace is
    active. The injector sits outside a replay interceptor, so faults can be
    combined with recorded fixtures.
    """
    injector = FaultInjector(faults, seed)
    token = interceptors_var.set((injector, *interceptors_var.get()))
    try:
        yield injector
    finally:
        interceptors_var.reset(token)


# -- distorted results ---------------------------------------------------------------


def _empty(result: Any, _: Fault) -> Any:
    for kind, empty in ((str, ""), (bytes, b""), (dict, {}), (list, []), (tuple, ()), (set, set())):
        if isinstance(result, kind):
            return empty
    return None


def _partial(result: Any, _: Fault) -> Any:
    if isinstance(result, dict):
        return dict(list(result.items())[: len(result) // 2])
    if isinstance(result, str | bytes | list | tuple):
        return result[: len(result) // 2]
    return None


def _malformed(result: Any, _: Fault) -> str:
    text = dumps(snapshot(result)[0])
    return text[: max(1, len(text) * 2 // 3)] if text[0] in "{[" else '{"result": ' + text


def _conflicting(result: Any, fault: Fault) -> Any:
    if fault.value is _UNSET:
        return _contradict(snapshot(result)[0])
    if isinstance(result, dict) and isinstance(fault.value, dict):
        return {**result, **copy.deepcopy(fault.value)}
    return copy.deepcopy(fault.value)


def _contradict(value: Any) -> Any:
    """Flip booleans and shift numbers; change text only if there are neither."""

    def walk(v: Any, text_too: bool) -> Any:
        if isinstance(v, dict):
            return {k: walk(x, text_too) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x, text_too) for x in v]
        if isinstance(v, bool):
            return not v
        if isinstance(v, int | float):
            return v + 1
        return f"not {v}" if text_too and isinstance(v, str) else v

    changed = walk(value, False)
    return walk(value, True) if dumps(changed) == dumps(value) else changed


def _duplicated(result: Any, _: Fault) -> Any:
    if isinstance(result, list):
        return [copy.deepcopy(x) for x in result for _ in range(2)]
    if isinstance(result, dict) and any(isinstance(v, list) for v in result.values()):
        return {k: _duplicated(v, _) if isinstance(v, list) else v for k, v in result.items()}
    return [result, copy.deepcopy(result)]


_DISTORT: dict[str, Callable[[Any, Fault], Any]] = {
    "empty_result": _empty, "partial_result": _partial, "malformed_json": _malformed,
    "conflicting_result": _conflicting, "duplicate_result": _duplicated,
}  # fmt: skip


# -- faults in event streams ------------------------------------------------------------


def duplicate_events(events: Sequence[Event], *, probability: float = 0.2, seed: int = 0) -> list[Event]:
    """Deliver some events twice, as an at-least-once transport would."""
    rng = random.Random(seed)  # noqa: S311
    return [e.model_copy(deep=True) for e in events for _ in range(2 if rng.random() < probability else 1)]


def reorder_events(events: Sequence[Event], *, window: int = 5, seed: int = 0) -> list[Event]:
    """Deliver events late by up to ``window`` positions. Their ``seq`` is unchanged."""
    rng = random.Random(seed)  # noqa: S311
    arrival = [i + rng.uniform(0, window) for i in range(len(events))]
    return [events[i].model_copy(deep=True) for i in sorted(range(len(events)), key=arrival.__getitem__)]


def drop_end_events(
    events: Sequence[Event], *, probability: float = 1.0, seed: int = 0, drop_trace_end: bool = False
) -> list[Event]:
    """Lose ``span.end`` events, as a crash would. ``drop_trace_end`` loses the last one too."""
    rng = random.Random(seed)  # noqa: S311
    return [
        e.model_copy(deep=True)
        for e in events
        if not (e.type is EventType.SPAN_END and rng.random() < probability)
        and not (drop_trace_end and e.type is EventType.TRACE_END)
    ]
