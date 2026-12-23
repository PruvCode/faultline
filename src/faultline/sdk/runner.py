"""Runs an agent function as one recorded execution.

Shared by replay, experiments, regression tests and the demo, so that all of
them record the task, configuration and outcome in the same way.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from ..core.models import Event, TraceBundle
from ..recorder.recorder import MemorySink
from ..security.redaction import CapturePolicy
from .api import trace
from .context import Interceptor, adopt_var, interceptors_var
from .runtime import runtime

#: agent(input, config) -> output, sync or async.
AgentFn = Callable[[Any, dict[str, Any]], Any | Awaitable[Any]]


@dataclass
class AgentRun:
    bundle: TraceBundle
    events: list[Event]
    output: Any = None
    error: BaseException | None = None
    config: dict[str, Any] = field(default_factory=dict)


def run_agent(
    agent: AgentFn, input: Any, config: dict[str, Any] | None = None, *, name: str | None = None,
    label: str | None = None, interceptors: Sequence[Interceptor] = (), timeout: float | None = None,
    policy: CapturePolicy | None = None, metadata: dict[str, Any] | None = None, tags: list[str] | None = None,
    experiment_id: str | None = None, replay_of: str | None = None,
) -> AgentRun:  # fmt: skip
    """Exceptions from the agent are captured on the result, not raised."""
    cfg = dict(config or {})
    sink = MemorySink(policy or runtime.policy)
    result: dict[str, Any] = {"output": None, "error": None}

    def body() -> None:
        interceptors_var.set((*interceptors, *interceptors_var.get()))
        tr = trace(
            name or getattr(agent, "__name__", "agent"), input=input, label=label, sink=sink, tags=tags,
            metadata={"config": cfg, **(metadata or {})}, experiment_id=experiment_id, replay_of=replay_of,
        )  # fmt: skip
        try:
            with tr:
                adopt_var.set(True)
                value = agent(input, dict(cfg))
                if inspect.isawaitable(value):
                    value = _wait(value, timeout)
                result["output"] = value
                if tr.output is None:
                    tr.output = value
        except (Exception, asyncio.CancelledError) as exc:
            result["error"] = exc

    contextvars.copy_context().run(body)
    return AgentRun(sink.bundle(), sink.events, result["output"], result["error"], cfg)


def _wait(value: Awaitable[Any], timeout: float | None) -> Any:
    async def main() -> Any:
        return await asyncio.wait_for(value, timeout)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(main())
    # Called from inside a running loop (notebook, async test): use a thread.
    import threading

    ctx, box = contextvars.copy_context(), {}

    def target() -> None:
        try:
            box["value"] = ctx.run(asyncio.run, main())
        except BaseException as exc:
            box["error"] = exc

    t = threading.Thread(target=target)
    t.start()
    t.join()
    if "error" in box:
        raise box["error"]
    return box["value"]
