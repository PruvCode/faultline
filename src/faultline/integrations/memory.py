"""Memory stores of any make, including TRACE Memory.

    memory = wrap_memory(memory, name="trace-memory", reads=["search"], writes=["add"])

The named methods are recorded as memory reads and writes. This is a generic
wrapper; it has not been tested with a TRACE Memory release.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import TypeVar

from ..core.errors import ConfigError
from ..core.models import SpanKind
from ..sdk.api import _Spec, _wrap

M = TypeVar("M")


def wrap_memory(memory: M, *, name: str, reads: Collection[str] = (), writes: Collection[str] = ()) -> M:
    """Replace the named methods on this object. Reads and writes may be sync or async."""
    for kind, methods in ((SpanKind.MEMORY_READ, reads), (SpanKind.MEMORY_WRITE, writes)):
        for m in methods:
            fn = getattr(memory, m, None)
            if not callable(fn):
                raise ConfigError(f"{type(memory).__name__} has no method {m!r}.")
            if not hasattr(fn, "__faultline__"):
                spec = _Spec(fn, kind, f"{name}.{m}", side_effect=kind is SpanKind.MEMORY_WRITE)
                setattr(memory, m, _wrap(fn, spec))
    return memory
