"""Replace one method of a client object with a recorded, replayable version."""

from __future__ import annotations

import functools
import inspect
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

from ..core.models import SpanKind
from ..sdk.api import _Spec, _wrap

_OMITTED = ("NotGiven", "Omit")


class RecordedStream:
    """Stands in for a client's stream object: iterate it, or use it in ``with``."""

    def __init__(self, items: Iterator[Any]) -> None:
        self._items = items

    def __iter__(self) -> Iterator[Any]:
        return self._items

    def __next__(self) -> Any:
        return next(self._items)

    def __enter__(self) -> RecordedStream:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        close = getattr(self._items, "close", None)
        if close:
            close()


class RecordedAsyncStream:
    def __init__(self, items: AsyncIterator[Any]) -> None:
        self._items = items

    def __aiter__(self) -> AsyncIterator[Any]:
        return self._items

    async def __anext__(self) -> Any:
        return await anext(self._items)

    async def __aenter__(self) -> RecordedAsyncStream:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def close(self) -> None:
        close = getattr(self._items, "aclose", None)
        if close:
            await close()


def record_requests(
    owner: Any, method: str, *, name: str, provider: str | None, is_async: bool,
    rebuild: Callable[[Any], Any], rebuild_chunk: Callable[[Any], Any],
) -> None:  # fmt: skip
    """Wrap ``owner.method(**request)``. ``rebuild`` turns recorded JSON back into
    the client's response type, so replayed code sees the objects it expects."""
    original = getattr(owner, method)
    if hasattr(original, "__faultline__"):
        return

    def wrap(fn: Callable[..., Any], make: Callable[[Any], Any]) -> Callable[..., Any]:
        return _wrap(fn, _Spec(fn, SpanKind.LLM, name, provider=provider, rebuild=make))

    # The clients mark omitted arguments with sentinels, which are not part of the request.
    def given(request: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in request.items() if type(v).__name__ not in _OMITTED}

    replacement: Callable[..., Any]
    if is_async:

        async def asend(**request: Any) -> Any:
            return await original(**request)

        async def astream(**request: Any) -> AsyncIterator[Any]:
            async with await original(**request) as s:
                async for chunk in s:
                    yield chunk

        aplain, achunks = wrap(asend, rebuild), wrap(astream, rebuild_chunk)

        async def areplacement(**request: Any) -> Any:
            request = given(request)
            if request.get("stream"):
                return RecordedAsyncStream(achunks(**request))
            return await aplain(**request)

        replacement = areplacement
    else:

        def send(**request: Any) -> Any:
            return original(**request)

        def stream(**request: Any) -> Iterator[Any]:
            with original(**request) as s:
                yield from s

        plain, chunks = wrap(send, rebuild), wrap(stream, rebuild_chunk)

        def sync_replacement(**request: Any) -> Any:
            request = given(request)
            return RecordedStream(chunks(**request)) if request.get("stream") else plain(**request)

        replacement = sync_replacement
    replacement = functools.update_wrapper(replacement, original)
    replacement.__faultline__ = True  # type: ignore[attr-defined]
    setattr(owner, method, replacement)


def is_async_client(client: Any) -> bool:
    return any(c.__name__.startswith("Async") for c in type(client).__mro__) or inspect.iscoroutinefunction(
        getattr(client, "close", None)
    )
