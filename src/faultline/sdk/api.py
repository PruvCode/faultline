"""The public recording API: trace(), decorators, span() and small helpers.

Two rules shape this module.

1. Without an active trace a decorated function is one contextvar read away from
   the original.
2. A failure in FAULTLINE's own code must not reach the application, except in
   strict mode or while calls are being intercepted (replay, fault injection),
   where carrying on could run a real side effect.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import inspect
import os
import platform
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from types import TracebackType
from typing import Any, TypeVar, overload

from pydantic import TypeAdapter

from ..core.canonical import dumps
from ..core.errors import FaultlineError, FixtureFidelityError
from ..core.models import ErrorCategory, EventType, OutcomeStatus, SpanKind, Usage, new_span_id
from ..core.values import host_id, restore, return_annotation, snapshot, worst
from ..recorder.recorder import MemorySink, Sink
from ..storage.artifacts import _SHA
from .context import (
    ActiveTrace,
    BoundaryCall,
    Substitute,
    adopt_var,
    interceptors_var,
    scope_var,
    span_var,
    trace_var,
)  # fmt: skip
from .runtime import runtime
from .usage import estimate_cost, extract_usage, model_config_of

F = TypeVar("F", bound=Callable[..., Any])
NOT_CAPTURED = {"$repr": "<not captured by policy>"}
_BOUNDARY = frozenset(
    {SpanKind.TOOL, SpanKind.LLM, SpanKind.RETRIEVAL, SpanKind.MEMORY_READ, SpanKind.MEMORY_WRITE}
)


# -- traces -----------------------------------------------------------------------


class trace:  # noqa: N801 - reads as a keyword: ``with trace("name"):``
    """Record everything inside the block as one execution.

    Works with ``with`` and ``async with``. Yields itself; set ``output`` and
    call ``outcome`` to say whether the task was achieved. ``config`` is what the
    agent ran with; replays and regression tests start from it.
    """

    def __init__(
        self, name: str, *, input: Any = None, label: str | None = None, session_id: str | None = None,
        experiment_id: str | None = None, project: str | None = None, tags: list[str] | None = None,
        metadata: Mapping[str, Any] | None = None, config: Mapping[str, Any] | None = None, replay_of: str | None = None, sink: Sink | None = None,
    ) -> None:  # fmt: skip
        self.name = name
        self._start = {
            "input": input, "label": label, "session_id": session_id, "experiment_id": experiment_id,
            "project": project, "tags": tags or [],
            "metadata": {**({} if config is None else {"config": dict(config)}), **(metadata or {})}, "replay_of": replay_of,
        }  # fmt: skip
        self._sink = sink
        self._active: ActiveTrace | None = None
        self._tokens: list[tuple[contextvars.ContextVar[Any], contextvars.Token[Any]]] = []
        self._owner = True

    @property
    def trace_id(self) -> str | None:
        """None when recording is disabled."""
        return self._active.trace_id if self._active else None

    @property
    def output(self) -> Any:
        return self._active.output if self._active else None

    @output.setter
    def output(self, value: Any) -> None:
        if self._active:
            self._active.output = value

    def outcome(self, success: bool | None, detail: str | None = None) -> None:
        """Record the task result as judged by application code."""
        if self._active:
            o = self._active.outcome
            o.status = (
                OutcomeStatus.UNKNOWN
                if success is None
                else OutcomeStatus.SUCCESS
                if success
                else OutcomeStatus.FAILURE
            )
            o.detail, o.source = detail, "asserted"

    def __enter__(self) -> trace:
        current = trace_var.get()
        if current is not None and adopt_var.get():
            self._active, self._owner = current, False
            return self
        if self._sink is None and not runtime.enabled:
            return self
        try:
            sink = self._sink or runtime.recorder
        except Exception as exc:
            if runtime.strict:
                raise
            runtime.warn_once(f"recording is off because storage could not be opened: {exc}")
            return self
        active = ActiveTrace(sink, runtime.pricing)
        d = self._start
        for field in ("input", "metadata"):
            d[field] = snapshot(d[field])[0]
        if d["input"] is not None and not sink.policy.capture_inputs:
            d["input"] = dict(NOT_CAPTURED)
        d["name"] = self.name
        d["project"] = d["project"] or runtime.project
        d["environment"] = environment()
        active.emit(EventType.TRACE_START, {k: v for k, v in d.items() if v is not None})
        self._active = active
        self._tokens = [
            (trace_var, trace_var.set(active)),
            (span_var, span_var.set(None)),
            (scope_var, scope_var.set(())),
        ]
        return self

    def __exit__(
        self, et: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        active = self._active
        if active is None or not self._owner:
            return
        for var, tok in reversed(self._tokens):
            var.reset(tok)
        self._tokens.clear()
        out = active.outcome
        if exc is not None and out.source == "none":
            out.status, out.source = OutcomeStatus.FAILURE, "exception"
            shown = active.sink.policy.capture_exceptions
            out.detail = f"{type(exc).__name__}: {exc}" if shown else type(exc).__name__
        keep = active.output is None or active.sink.policy.capture_outputs
        active.emit(EventType.TRACE_END, {
            "status": "error" if exc is not None else "ok", "output": snapshot(active.output)[0] if keep else dict(NOT_CAPTURED),
            "outcome": out.model_dump(mode="json"), "dropped_events": active.sink.dropped(active.trace_id),
            "metadata": snapshot(active.metadata)[0],
        })  # fmt: skip

    async def __aenter__(self) -> trace:
        return self.__enter__()

    async def __aexit__(self, et: Any, exc: Any, tb: Any) -> None:
        self.__exit__(et, exc, tb)


@functools.cache
def _static_environment() -> dict[str, Any]:
    from .. import __version__

    return {
        "host": host_id(), "python": platform.python_version(), "platform": sys.platform,
        "machine": platform.machine(), "faultline": __version__,
    }  # fmt: skip


def environment() -> dict[str, Any]:
    return {**_static_environment(), "pid": os.getpid()}


# -- spans -------------------------------------------------------------------------


class SpanHandle:
    """An open span. Obtained from ``span()``; also what decorators use."""

    def __init__(
        self, active: ActiveTrace, kind: SpanKind, name: str, inputs: Any = None, *, side_effect: bool = False,
        attempt: int = 1, model: dict[str, Any] | None = None, attributes: Mapping[str, Any] | None = None,
        depends_on: list[str] | None = None,
    ) -> None:  # fmt: skip
        self.active, self.kind, self.name = active, kind, name
        self.span_id = new_span_id()
        self.side_effect, self.attempt, self.model = side_effect, attempt, model
        policy = active.sink.policy
        capture = policy.capture_inputs and name not in policy.skip_names
        self.inputs = snapshot(inputs)[0] if capture else dict(NOT_CAPTURED)
        self.output: Any = None
        self.fidelity = "exact"
        self.streamed = False
        self.usage: Usage | None = None
        self.cost_usd: float | None = None
        self.attributes: dict[str, Any] = {}
        self._deps = list(depends_on or [])
        self._ended = False
        data: dict[str, Any] = {
            "parent_id": span_var.get(),
            "kind": kind.value,
            "name": name,
            "input": self.inputs,
        }
        if side_effect:
            data["side_effect"] = True
        if attempt != 1:
            data["attempt"] = attempt
        if model:
            data["model"] = model
        if attributes:
            data["attributes"] = snapshot(attributes)[0]
        if self._deps:
            data["depends_on"] = list(self._deps)
        active.emit(EventType.SPAN_START, data, self.span_id)

    def set_output(self, value: Any) -> None:
        policy = self.active.sink.policy
        if policy.capture_outputs and self.name not in policy.skip_names:
            self.output, self.fidelity = snapshot(value)
        else:
            self.output, self.fidelity = dict(NOT_CAPTURED), "lossy"

    def set_usage(self, usage: Usage | None = None, **counts: int | None) -> None:
        self.usage = usage or Usage(**counts)

    def set_cost(self, usd: float) -> None:
        """Cost as billed by the provider (recorded as such, not as an estimate)."""
        self.cost_usd = usd

    def set_attributes(self, **attrs: Any) -> None:
        self.attributes.update(attrs)

    def depends_on(self, *spans: SpanHandle | str) -> None:
        self._deps.extend(s if isinstance(s, str) else s.span_id for s in spans)

    def event(self, name: str, data: Any = None) -> None:
        self.active.emit(EventType.SPAN_EVENT, {"name": name, "data": snapshot(data)[0]}, self.span_id)

    def end(self, exc: BaseException | None = None) -> None:
        if self._ended:
            return
        self._ended = True
        d: dict[str, Any] = {"status": "ok" if exc is None else "error", "output": self.output}
        if self.fidelity != "exact":
            d["fidelity"] = self.fidelity
        if self.streamed:
            d["streamed"] = True
        if exc is not None and self.active.sink.policy.capture_exceptions:
            d["error"] = {
                "type": type(exc).__name__,
                "message": str(exc)[:4000],
                "category": categorize(exc).value,
            }
        elif exc is not None:
            d["error"] = {"type": type(exc).__name__, "message": "", "category": categorize(exc).value}
        if self.kind is SpanKind.LLM:
            usage = self.usage or extract_usage(self.output)
            if usage:
                d["usage"] = usage.model_dump(exclude_none=True)
            if self.cost_usd is not None:
                d["cost"] = {"usd": self.cost_usd, "source": "provider"}
            else:
                name = (self.model or {}).get("model")
                d["cost"] = estimate_cost(name, usage, self.active.pricing).model_dump()
            if self.model:
                d["model"] = self.model
        if self._deps:
            d["depends_on"] = self._deps
        if self.attributes:
            d["attributes"] = snapshot(self.attributes)[0]
        self.active.emit(EventType.SPAN_END, d, self.span_id)


class _NullSpan:
    """Stands in for SpanHandle when nothing is being recorded."""

    span_id = ""
    output: Any = None
    streamed = False

    def __getattr__(self, _: str) -> Callable[..., None]:
        return lambda *a, **k: None


class span:  # noqa: N801
    """Record a block by hand: ``with span("tool", "search", input=q) as s:``.

    A hand-made span is only recorded. It cannot be replayed from a fixture,
    because FAULTLINE has no function to substitute; use ``call`` or a decorator.
    """

    def __init__(self, kind: SpanKind | str, name: str, *, input: Any = None, **options: Any) -> None:
        self._args = (SpanKind(kind), name, input)
        self._options = options
        self._handle: SpanHandle | None = None
        self._token: contextvars.Token[str | None] | None = None

    def __enter__(self) -> SpanHandle:
        active = trace_var.get()
        if active is None:
            return _NullSpan()  # type: ignore[return-value]
        kind, name, inputs = self._args
        self._handle = SpanHandle(active, kind, name, inputs, **self._options)
        self._token = span_var.set(self._handle.span_id)
        return self._handle

    def __exit__(self, et: Any, exc: BaseException | None, tb: Any) -> None:
        if self._handle is not None and self._token is not None:
            span_var.reset(self._token)
            self._handle.end(exc)

    async def __aenter__(self) -> SpanHandle:
        return self.__enter__()

    async def __aexit__(self, et: Any, exc: Any, tb: Any) -> None:
        self.__exit__(et, exc, tb)


def categorize(exc: BaseException) -> ErrorCategory:
    """Best-effort error class, from type and status code only."""
    name = type(exc).__name__.lower()
    status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if isinstance(exc, TimeoutError) or "timeout" in name or status in (408, 504):
        return ErrorCategory.TIMEOUT
    if status == 429 or "ratelimit" in name:
        return ErrorCategory.RATE_LIMIT
    if isinstance(exc, asyncio.CancelledError | KeyboardInterrupt | GeneratorExit):
        return ErrorCategory.CANCELLED
    if (
        isinstance(exc, PermissionError)
        or status in (401, 403)
        or "permission" in name
        or "forbidden" in name
    ):
        return ErrorCategory.PERMISSION
    if "jsondecode" in name or "parse" in name:
        return ErrorCategory.PARSE
    if isinstance(exc, TypeError | ValueError) or "validation" in name:
        return ErrorCategory.INVALID_ARGUMENTS
    if (
        isinstance(exc, ConnectionError)
        or (isinstance(status, int) and status >= 500)
        or "provider" in name
        or "unavailable" in name
        or "apierror" in name
        or "connection" in name
    ):
        return ErrorCategory.PROVIDER
    return ErrorCategory.EXCEPTION


# -- decorated calls -------------------------------------------------------------------


class _Spec:
    """Everything about a decorated function that can be computed once."""

    def __init__(self, fn: Callable[..., Any], kind: SpanKind, name: str | None, **o: Any) -> None:
        self.fn, self.kind = fn, kind
        self.name: str = name or getattr(fn, "__name__", None) or type(fn).__name__
        self.side_effect: bool = bool(o.pop("side_effect", False))
        self.local: bool = bool(o.pop("local", False))
        self.retries: int = o.pop("retries", 0)
        self.retry_on: tuple[type[BaseException], ...] = o.pop("retry_on", (Exception,))
        self.backoff: float = o.pop("backoff", 0.0)
        self.provider: str | None = o.pop("provider", None)
        self.model: str | None = o.pop("model", None)
        self.prompt_version: str | None = o.pop("prompt_version", None)
        self.attributes: dict[str, Any] = o.pop("attributes", None) or {}
        self.rebuild: Callable[[Any], Any] | None = o.pop("rebuild", None)
        if o:
            raise TypeError(f"unknown options: {', '.join(o)}")
        self.boundary = kind in _BOUNDARY
        try:
            self.signature: inspect.Signature | None = inspect.signature(fn)
        except (TypeError, ValueError):
            self.signature = None

    def inputs(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
        if self.signature is not None:
            try:
                bound = self.signature.bind(*args, **kwargs)
            except TypeError:
                pass  # let the real call raise the real error
            else:
                bound.apply_defaults()
                out: dict[str, Any] = {}
                for k, v in bound.arguments.items():
                    param = self.signature.parameters[k]
                    if param.kind is param.VAR_KEYWORD:
                        out.update(v)
                    elif k in ("self", "cls") and param is next(iter(self.signature.parameters.values())):
                        continue
                    elif param.kind is not param.VAR_POSITIONAL or v:
                        out[k] = v
                return out
        return {"args": list(args), **kwargs}

    @functools.cached_property
    def adapter(self) -> TypeAdapter[Any] | None:
        hint = return_annotation(self.fn)
        if hint is None:
            return None
        try:
            return TypeAdapter(hint)
        except Exception:
            return None


class _Call:
    """One execution of a decorated function while a trace is active."""

    __slots__ = ("spec", "active", "handle", "boundary", "chain", "ran", "_tokens")

    def __init__(
        self, spec: _Spec, active: ActiveTrace, args: tuple[Any, ...], kwargs: dict[str, Any], attempt: int
    ) -> None:
        self.spec, self.active = spec, active
        inputs = spec.inputs(args, kwargs)
        model = None
        if spec.kind is SpanKind.LLM:
            m = inputs.get("model")
            model = {"provider": spec.provider, "model": spec.model or (m if isinstance(m, str) else None),
                     "config": model_config_of(inputs), "prompt_version": spec.prompt_version or _prompt_version.get()}  # fmt: skip
        self.handle = SpanHandle(active, spec.kind, spec.name, inputs, side_effect=spec.side_effect, attempt=attempt,
                                 model=model, attributes=spec.attributes)  # fmt: skip
        self.chain = interceptors_var.get() if spec.boundary else ()
        self.boundary = None
        if self.chain:
            self.boundary = BoundaryCall(spec.kind, spec.name, self.handle.inputs, self.handle.span_id,
                                         spec.side_effect, attempt, model, scope_var.get(), spec.local, spec.retry_on)  # fmt: skip
        self.ran: list[Any] = []
        self._tokens: list[Any] = []

    def enter(self) -> None:
        self._tokens = [(span_var, span_var.set(self.handle.span_id))]
        if self.spec.kind in (SpanKind.TASK, SpanKind.AGENT):
            self._tokens.append((scope_var, scope_var.set((*scope_var.get(), self.spec.name))))

    def leave(self) -> None:
        for var, tok in reversed(self._tokens):
            var.reset(tok)
        self._tokens = []

    def substitute(self) -> Substitute | None:
        """Ask interceptors, outermost first, whether to skip the real call."""
        for i in self.chain:
            sub = i.before(self.boundary)  # type: ignore[arg-type]
            if sub is not None:
                if sub.provenance:
                    self.handle.attributes.update(sub.provenance)
                return sub
            self.ran.append(i)
        return None

    def value_of(self, sub: Substitute) -> Any:
        if sub.error is not None:
            raise sub.error
        return sub.value if sub.raw else rebuild(self.spec, sub.value, sub.fidelity)

    def filtered(self, result: Any) -> Any:
        for i in reversed(self.ran):
            result = i.after(self.boundary, result)
        return result

    def finish(self, result: Any) -> Any:
        self.handle.set_output(result)
        self.handle.end()
        return result

    def fail(self, exc: BaseException) -> None:
        self.handle.end(exc)


def rebuild(spec: _Spec, value: Any, fidelity: str) -> Any:
    """Turn a recorded value back into what the function would have returned."""
    if spec.rebuild is not None:
        return spec.rebuild(restore(value))
    if fidelity == "exact":
        return restore(value)
    if spec.adapter is not None:
        try:
            return spec.adapter.validate_python(restore(value))
        except Exception as e:
            raise FixtureFidelityError(
                f"The recorded result of {spec.name!r} does not fit its return annotation: {e}"
            ) from e
    raise FixtureFidelityError(
        f"The recorded result of {spec.name!r} is {fidelity}: it was not plain JSON data, so the original object cannot be rebuilt.",
        hint=f"Annotate the return type of {spec.name!r} with a Pydantic model or dataclass, or return JSON data.",
    )


def _begin(
    spec: _Spec, active: ActiveTrace, args: tuple[Any, ...], kwargs: dict[str, Any], attempt: int
) -> _Call | None:
    try:
        return _Call(spec, active, args, kwargs, attempt)
    except Exception as exc:
        if interceptors_var.get() or isinstance(exc, FaultlineError):
            raise
        active.sink.note_error(spec.name, exc)
        return None


def _wrap(fn: F, spec: _Spec) -> F:
    # Optional instrumentation errors after the call has begun are confined to
    # snapshotting, which never raises for any input it is given.
    if inspect.isasyncgenfunction(fn):

        @functools.wraps(fn)
        async def agen(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
            active = trace_var.get()
            call = _begin(spec, active, args, kwargs, 1) if active else None
            if call is None:
                async for item in fn(*args, **kwargs):
                    yield item
                return
            chunks: list[Any] = []
            call.handle.streamed = True
            source: Any = None
            try:
                sub = call.substitute()
                if sub is not None:
                    for item in _stream_items(call, sub):
                        chunks.append(item)
                        yield item
                else:
                    source = fn(*args, **kwargs)
                    while True:
                        call.enter()  # only while the producer runs, not the consumer
                        try:
                            item = await anext(source)
                        except StopAsyncIteration:
                            break
                        finally:
                            call.leave()
                        _first_chunk(call, chunks)
                        chunks.append(item)
                        yield item
                call.finish(chunks)
            except GeneratorExit:
                call.handle.set_attributes(stream_closed_early=True)
                call.finish(chunks)
                raise
            except BaseException as exc:
                call.handle.set_output(chunks)
                call.fail(exc)
                raise
            finally:
                if source is not None:
                    await source.aclose()

        return _mark(agen, spec)

    if inspect.isgeneratorfunction(fn):

        @functools.wraps(fn)
        def gen(*args: Any, **kwargs: Any) -> Iterator[Any]:
            active = trace_var.get()
            call = _begin(spec, active, args, kwargs, 1) if active else None
            if call is None:
                yield from fn(*args, **kwargs)
                return
            chunks: list[Any] = []
            call.handle.streamed = True
            source: Any = None
            try:
                sub = call.substitute()
                if sub is not None:
                    for item in _stream_items(call, sub):
                        chunks.append(item)
                        yield item
                else:
                    source = fn(*args, **kwargs)
                    while True:
                        call.enter()
                        try:
                            item = next(source)
                        except StopIteration:
                            break
                        finally:
                            call.leave()
                        _first_chunk(call, chunks)
                        chunks.append(item)
                        yield item
                call.finish(chunks)
            except GeneratorExit:
                call.handle.set_attributes(stream_closed_early=True)
                call.finish(chunks)
                raise
            except BaseException as exc:
                call.handle.set_output(chunks)
                call.fail(exc)
                raise
            finally:
                if source is not None:
                    source.close()

        return _mark(gen, spec)

    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def awrapper(*args: Any, **kwargs: Any) -> Any:
            active = trace_var.get()
            if active is None and not _wants_auto_trace(spec):
                return await fn(*args, **kwargs)
            if active is None:
                async with trace(spec.name, input=spec.inputs(args, kwargs)) as tr:
                    if tr.trace_id is None:
                        return await fn(*args, **kwargs)
                    tr.output = await awrapper(*args, **kwargs)
                    return tr.output
            for attempt in range(1, spec.retries + 2):
                call = _begin(spec, active, args, kwargs, attempt)
                if call is None:
                    return await fn(*args, **kwargs)
                call.enter()
                try:
                    sub = call.substitute()
                    result = call.value_of(sub) if sub is not None else await fn(*args, **kwargs)
                    return call.finish(call.filtered(result) if call.ran else result)
                except BaseException as exc:
                    call.fail(exc)
                    if attempt > spec.retries or not _retryable(spec, exc):
                        raise
                finally:
                    call.leave()
                if spec.backoff:
                    await asyncio.sleep(spec.backoff * 2 ** (attempt - 1))
            raise AssertionError("unreachable")

        return _mark(awrapper, spec)

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        active = trace_var.get()
        if active is None:
            if not _wants_auto_trace(spec):
                return fn(*args, **kwargs)
            with trace(spec.name, input=spec.inputs(args, kwargs)) as tr:
                if tr.trace_id is None:
                    return fn(*args, **kwargs)
                tr.output = wrapper(*args, **kwargs)
                return tr.output
        for attempt in range(1, spec.retries + 2):
            call = _begin(spec, active, args, kwargs, attempt)
            if call is None:
                return fn(*args, **kwargs)
            call.enter()
            try:
                sub = call.substitute()
                result = call.value_of(sub) if sub is not None else fn(*args, **kwargs)
                return call.finish(call.filtered(result) if call.ran else result)
            except BaseException as exc:
                call.fail(exc)
                if attempt > spec.retries or not _retryable(spec, exc):
                    raise
            finally:
                call.leave()
            if spec.backoff:
                time.sleep(spec.backoff * 2 ** (attempt - 1))
        raise AssertionError("unreachable")

    return _mark(wrapper, spec)


def _retryable(spec: _Spec, exc: BaseException) -> bool:
    return isinstance(exc, spec.retry_on) and not isinstance(exc, FaultlineError)


def _wants_auto_trace(spec: _Spec) -> bool:
    return runtime.auto_trace and spec.kind in (SpanKind.TASK, SpanKind.AGENT) and runtime.enabled


def _first_chunk(call: _Call, chunks: list[Any]) -> None:
    if not chunks:
        call.handle.event("first_chunk")


def _stream_items(call: _Call, sub: Substitute) -> Iterator[Any]:
    if sub.stream is not None:
        for v in sub.stream:
            yield v if sub.raw else rebuild_item(call.spec, v, sub.fidelity)
        if sub.error is not None:
            raise sub.error
        return
    value = call.value_of(sub)
    yield from (value if isinstance(value, list) else [value])


def rebuild_item(spec: _Spec, value: Any, fidelity: str) -> Any:
    if fidelity == "exact":
        return restore(value)
    if spec.rebuild is not None:
        return spec.rebuild(restore(value))
    raise FixtureFidelityError(
        f"Recorded stream chunks of {spec.name!r} are {fidelity} and cannot be rebuilt.",
        hint="Yield JSON data (strings or dicts), or pass rebuild= to the decorator.",
    )


def _mark(wrapper: Any, spec: _Spec) -> Any:
    wrapper.__faultline__ = spec
    return wrapper


def _decorator(
    kind: SpanKind, fn: Callable[..., Any] | None, name: str | None, options: dict[str, Any]
) -> Any:
    def apply(f: Callable[..., Any]) -> Any:
        return _wrap(f, _Spec(f, kind, name, **options))

    return apply(fn) if fn is not None else apply


@overload
def task(fn: F, /) -> F: ...
@overload
def task(*, name: str | None = None, attributes: dict[str, Any] | None = None) -> Callable[[F], F]: ...
def task(fn: Any = None, /, *, name: str | None = None, **options: Any) -> Any:
    """A unit of orchestration. Groups the calls made inside it."""
    return _decorator(SpanKind.TASK, fn, name, options)


@overload
def agent(fn: F, /) -> F: ...
@overload
def agent(*, name: str | None = None, attributes: dict[str, Any] | None = None) -> Callable[[F], F]: ...
def agent(fn: Any = None, /, *, name: str | None = None, **options: Any) -> Any:
    """Like ``task``, for a named agent in a multi-agent system."""
    return _decorator(SpanKind.AGENT, fn, name, options)


@overload
def tool(fn: F, /) -> F: ...
@overload
def tool(
    *, name: str | None = None, side_effect: bool = False, local: bool = False, retries: int = 0,
    retry_on: tuple[type[BaseException], ...] = ..., backoff: float = 0.0,
    attributes: dict[str, Any] | None = None, rebuild: Callable[[Any], Any] | None = None,
) -> Callable[[F], F]: ...  # fmt: skip
def tool(fn: Any = None, /, *, name: str | None = None, **options: Any) -> Any:
    """A tool the agent can call.

    ``side_effect=True`` marks calls that change the outside world. Replay never
    runs those for real unless live mode allows the tool by name.

    ``local=True`` declares that calling the function costs nothing and touches
    nothing outside the process, so a counterfactual replay may run it when the
    recording has no answer for a new request. FAULTLINE cannot check this.
    """
    return _decorator(SpanKind.TOOL, fn, name, options)


@overload
def retrieval(fn: F, /) -> F: ...
@overload
def retrieval(
    *, name: str | None = None, retries: int = 0, rebuild: Callable[[Any], Any] | None = None
) -> Callable[[F], F]: ...
def retrieval(fn: Any = None, /, *, name: str | None = None, **options: Any) -> Any:
    """A context lookup, such as a vector or keyword search."""
    return _decorator(SpanKind.RETRIEVAL, fn, name, options)


@overload
def llm(fn: F, /) -> F: ...
@overload
def llm(
    *, name: str | None = None, provider: str | None = None, model: str | None = None,
    prompt_version: str | None = None, local: bool = False, retries: int = 0, retry_on: tuple[type[BaseException], ...] = ...,
    backoff: float = 0.0, rebuild: Callable[[Any], Any] | None = None,
) -> Callable[[F], F]: ...  # fmt: skip
def llm(fn: Any = None, /, *, name: str | None = None, **options: Any) -> Any:
    """A model request. Token usage is read from a ``usage`` field in the result;
    ``model`` defaults to the function's ``model`` argument."""
    return _decorator(SpanKind.LLM, fn, name, options)


def call(
    kind: SpanKind | str,
    name: str,
    fn: Callable[..., Any],
    /,
    *args: Any,
    _options: dict[str, Any] | None = None,
    **kwargs: Any,
) -> Any:
    """Record (and make replayable) one call to a function you do not own."""
    return _wrap(fn, _Spec(fn, SpanKind(kind), name, **(_options or {})))(*args, **kwargs)


# -- small helpers ---------------------------------------------------------------------------

_prompt_version: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "faultline_prompt_version", default=None
)


def prompt_version(version: str | None) -> None:
    """Tag later model requests in this context with a prompt version."""
    _prompt_version.set(version)


def current_span() -> str | None:
    return span_var.get()


def handoff(source: str, target: str, payload: Any = None) -> None:
    """Record that one agent passed control to another."""
    with span(
        SpanKind.HANDOFF, f"{source} -> {target}", input=payload, attributes={"from": source, "to": target}
    ):
        pass


def outcome(success: bool | None, detail: str | None = None) -> None:
    """Record whether the task succeeded, on whichever trace is active."""
    active = trace_var.get()
    if active is not None:
        o = active.outcome
        o.status = (
            OutcomeStatus.UNKNOWN
            if success is None
            else OutcomeStatus.SUCCESS
            if success
            else OutcomeStatus.FAILURE
        )
        o.detail, o.source = detail, "asserted"


def record_state(name: str, value: Any) -> None:
    """Record a snapshot of application state, for state assertions and diffs."""
    with span(SpanKind.STATE, name) as s:
        s.set_output(value)


def memory_read(store: str, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    return call(SpanKind.MEMORY_READ, store, fn, *args, **kwargs)


def memory_write(store: str, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    return call(SpanKind.MEMORY_WRITE, store, fn, *args, _options={"side_effect": True}, **kwargs)


def artifact(name: str, data: Any, media_type: str | None = None) -> str | None:
    """Store a file produced or consumed by the current step. Returns its id.

    Text is redacted, also when given as UTF-8 bytes. Other bytes are stored as
    they are. Any other value is stored as JSON."""
    active = trace_var.get()
    if active is None:
        return None
    media = media_type
    if isinstance(data, bytes | bytearray | memoryview):
        raw = bytes(data)
        with contextlib.suppress(UnicodeDecodeError):
            raw = active.sink.policy.text(raw.decode()).encode()
        media = media or "application/octet-stream"
    elif isinstance(data, str):
        raw, media = active.sink.policy.text(data).encode(), media or "text/plain"
    else:
        raw = dumps(active.sink.policy.clean(snapshot(data)[0])).encode()
        media = media or "application/json"
    if isinstance(active.sink, MemorySink):
        import hashlib

        sha = hashlib.sha256(raw).hexdigest()
    else:
        sha = active.sink.store.artifacts.put(raw, media).sha256  # type: ignore[attr-defined]
    assert _SHA.fullmatch(sha)
    with span(SpanKind.CUSTOM, f"artifact:{name}") as s:
        # Its own field, not part of the data: application values that look like
        # references are escaped, so that nobody can forge one.
        s.active.emit(
            EventType.SPAN_EVENT,
            {
                "name": "artifact",
                "data": {"sha256": sha, "name": name, "size": len(raw), "media_type": media},
                "artifact": {"$artifact": sha, "media_type": media},
            },
            s.span_id,
        )
    return sha


def in_context(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Carry the current trace into another thread: ``pool.submit(in_context(f))``."""
    ctx = contextvars.copy_context()
    return lambda *a, **k: ctx.copy().run(fn, *a, **k)


__all__ = [
    "SpanHandle", "agent", "artifact", "call", "categorize", "current_span", "environment", "handoff", "in_context",
    "llm", "memory_read", "memory_write", "outcome", "prompt_version", "record_state", "retrieval", "span", "task", "tool",
    "trace", "worst",
]  # fmt: skip
