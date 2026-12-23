"""Calls agent functions that may be sync or async from synchronous code."""

from __future__ import annotations

import asyncio
import contextvars
import inspect
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any


def invoke(fn: Callable[..., Any], *args: Any) -> Any:
    """Call ``fn`` and wait for the result if it is awaitable.

    Inside a running event loop the coroutine runs on a helper thread, with the
    caller's context variables, because that loop cannot be re-entered.
    """
    result = fn(*args)
    if not inspect.isawaitable(result):
        return result

    async def wait() -> Any:
        return await result

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(wait())
    context = contextvars.copy_context()
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(context.run, asyncio.run, wait()).result()
