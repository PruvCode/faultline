"""Ambient state. Everything lives in contextvars, so concurrent asyncio tasks
each see their own current trace and span."""

from __future__ import annotations

import itertools
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..core.models import Event, EventType, Outcome, SpanKind, new_trace_id
from ..recorder.recorder import Sink


class ActiveTrace:
    __slots__ = ("trace_id", "sink", "output", "outcome", "metadata", "_seq", "_prefix", "pricing")

    def __init__(self, sink: Sink, pricing: dict[str, Any] | None = None) -> None:
        self.trace_id = new_trace_id()
        self.sink = sink
        self.output: Any = None
        self.outcome = Outcome()
        self.metadata: dict[str, Any] = {}
        self.pricing = pricing or {}
        self._seq = itertools.count()  # next() is atomic under the GIL
        self._prefix = self.trace_id[:12]

    def emit(self, type: EventType, data: dict[str, Any], span_id: str | None = None) -> int:
        seq = next(self._seq)
        self.sink.put(
            Event.model_construct(
                schema_version=1, event_id=f"{self._prefix}-{seq:x}", trace_id=self.trace_id, span_id=span_id,
                seq=seq, type=type, ts=time.time(), mono_ns=time.perf_counter_ns(), data=data,
            )
        )  # fmt: skip
        return seq


@dataclass
class BoundaryCall:
    """A tool, model, retrieval or memory call that is about to run."""

    kind: SpanKind
    name: str
    inputs: Any
    span_id: str
    side_effect: bool = False
    attempt: int = 1
    model: dict[str, Any] | None = None
    scope: tuple[str, ...] = ()
    local: bool = False
    """Declared safe to run during a counterfactual replay."""
    exceptions: tuple[type[BaseException], ...] = ()
    """Exception classes the caller handles; used to rebuild recorded errors."""


@dataclass
class Substitute:
    """An interceptor's decision not to run the real function."""

    value: Any = None
    """JSON snapshot (see core.values), or a live object when ``raw`` is set."""
    fidelity: str = "exact"
    raw: bool = False
    error: BaseException | None = None
    stream: list[Any] | None = None
    provenance: dict[str, Any] = field(default_factory=dict)


class Interceptor(Protocol):
    """Hook on every boundary call: how replay and fault injection work."""

    def before(self, call: BoundaryCall) -> Substitute | None: ...

    def after(self, call: BoundaryCall, result: Any) -> Any: ...


trace_var: ContextVar[ActiveTrace | None] = ContextVar("faultline_trace", default=None)
span_var: ContextVar[str | None] = ContextVar("faultline_span", default=None)
scope_var: ContextVar[tuple[str, ...]] = ContextVar("faultline_scope", default=())
interceptors_var: ContextVar[tuple[Interceptor, ...]] = ContextVar("faultline_interceptors", default=())
#: Set by the replay and experiment runners: trace() blocks inside agent code
#: then join the runner's trace instead of opening another one.
adopt_var: ContextVar[bool] = ContextVar("faultline_adopt", default=False)
