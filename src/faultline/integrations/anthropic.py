"""Anthropic client.

    from anthropic import Anthropic
    from faultline.integrations.anthropic import wrap_anthropic

    client = wrap_anthropic(Anthropic())

Recorded: ``messages.create``, with and without ``stream=True``. The
``messages.stream()`` helper and ``beta`` namespaces are not recorded. Thinking
blocks are removed before anything is stored, so they are missing from replays.
"""

from __future__ import annotations

from typing import Any, TypeVar

from pydantic import TypeAdapter

from ._methods import is_async_client, record_requests

C = TypeVar("C")


def wrap_anthropic(client: C) -> C:
    from anthropic.types import Message, RawMessageStreamEvent

    event: TypeAdapter[Any] = TypeAdapter(RawMessageStreamEvent)
    c: Any = client
    record_requests(
        c.messages, "create", name="messages", provider="anthropic", is_async=is_async_client(client),
        rebuild=lambda v: Message.construct(**v), rebuild_chunk=event.validate_python,
    )  # fmt: skip
    return client
