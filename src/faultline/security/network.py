"""Blocks outgoing connections while replayed code runs.

Implemented as an interpreter audit hook, so it also covers libraries that are
not instrumented. It is a guard against accidents, not a sandbox: subprocesses,
native extensions, and threads started without the current context bypass it.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from ..core.errors import PermissionDeniedError

_allowed: ContextVar[frozenset[str] | None] = ContextVar("faultline_network", default=None)
_installed = False


def _hook(event: str, args: tuple[Any, ...]) -> None:
    if event not in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        return
    allowed = _allowed.get()
    if allowed is None or "*" in allowed:
        return
    if event == "socket.getaddrinfo":
        host = args[0]
    else:
        address = args[1]
        if not isinstance(address, tuple):
            return  # unix socket
        host = address[0]
    if isinstance(host, bytes):
        host = host.decode(errors="replace")
    if host not in allowed and host not in _resolved.get():
        raise PermissionDeniedError(
            f"Network access to {host!r} was blocked during replay.",
            hint="Wrap the call with @tool or @llm so it can be replayed, or allow the host in live mode.",
        )


_resolved: ContextVar[frozenset[str]] = ContextVar("faultline_network_resolved", default=frozenset())


@contextmanager
def restrict_network(hosts: tuple[str, ...] = ()) -> Iterator[None]:
    """Allow connections only to ``hosts`` (names or addresses; ``*`` for all)."""
    global _installed
    if not _installed:
        sys.addaudithook(_hook)
        _installed = True
    resolved: set[str] = set()
    if hosts and "*" not in hosts:
        import socket

        # Connections use addresses; look up what the allowed names mean first.
        for h in hosts:
            try:
                resolved.update(str(i[4][0]) for i in socket.getaddrinfo(h, None))
            except OSError:
                continue
    t1, t2 = _allowed.set(frozenset(hosts)), _resolved.set(frozenset(resolved))
    try:
        yield
    finally:
        _allowed.reset(t1)
        _resolved.reset(t2)
