"""Short ways to record executions in memory."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from faultline import trace
from faultline.core.models import TraceBundle
from faultline.recorder.recorder import MemorySink
from faultline.sdk.runtime import runtime


def bundle(fn: Callable[[trace], Any], *, input: Any = None, metadata: dict | None = None) -> TraceBundle:
    """Record ``fn(trace)``. An exception ends the trace, as in real use."""
    sink = MemorySink(runtime.policy)
    try:
        with trace("run", input=input, metadata=metadata, sink=sink) as t:
            out = fn(t)
            if t.output is None:
                t.output = out
    except Exception:  # noqa: S110
        pass
    return sink.bundle()


def boom(exc: BaseException) -> Any:
    raise exc


def quietly(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except Exception:
        return None
