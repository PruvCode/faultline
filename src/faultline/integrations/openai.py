"""OpenAI and OpenAI-compatible servers (Ollama, MLX, vLLM, LM Studio).

    from openai import OpenAI
    from faultline.integrations.openai import wrap_openai

    client = wrap_openai(OpenAI(base_url="http://localhost:11434/v1", api_key="unused"))

Recorded: ``chat.completions.create`` and ``responses.create``, with and without
streaming. Not recorded: ``parse``, ``stream`` and ``with_raw_response`` helpers,
and copies made with ``with_options`` (wrap the copy). A streamed request is sent
when the stream is first read.
"""

from __future__ import annotations

from typing import Any, TypeVar

from pydantic import TypeAdapter

from ._methods import is_async_client, record_requests

C = TypeVar("C")


def wrap_openai(client: C, *, provider: str = "openai") -> C:
    """Record the client's requests while a trace is active. Changes and returns
    the same client."""
    from openai.types.chat import ChatCompletion, ChatCompletionChunk
    from openai.types.responses import Response, ResponseStreamEvent

    asynchronous = is_async_client(client)
    c: Any = client
    # construct() is lenient: compatible servers leave out fields OpenAI requires.
    record_requests(
        c.chat.completions, "create", name="chat.completions", provider=provider, is_async=asynchronous,
        rebuild=lambda v: ChatCompletion.construct(**v),
        rebuild_chunk=lambda v: ChatCompletionChunk.construct(**v),
    )  # fmt: skip
    event: TypeAdapter[Any] = TypeAdapter(ResponseStreamEvent)
    record_requests(
        c.responses, "create", name="responses", provider=provider, is_async=asynchronous,
        rebuild=lambda v: Response.construct(**v), rebuild_chunk=event.validate_python,
    )  # fmt: skip
    return client
