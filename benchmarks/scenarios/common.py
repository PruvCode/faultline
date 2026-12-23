"""Building blocks the scenarios share: a scripted model, an agent loop, keyword search and cooperative delays."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable, Mapping
from typing import Any

from faultline import llm

from .base import PRICING

Messages = list[dict[str, Any]]


def use(name: str, /, **arguments: Any) -> dict[str, Any]:
    """A tool call requested by a scripted model."""
    return {"name": name, "arguments": arguments}


def system(text: str) -> dict[str, Any]:
    return {"role": "system", "content": text}


def user(text: str) -> dict[str, Any]:
    return {"role": "user", "content": text}


def got(messages: Messages, tool: str) -> list[Any]:
    """Results the conversation holds for one tool, oldest first."""
    return [m["content"] for m in messages if m["role"] == "tool" and m["name"] == tool]


def tokens(value: Any) -> int:
    return len(json.dumps(value)) // 4 + 1


def make_llm(
    policy: Callable[[Messages, dict[str, Any]], Any], name: str = "chat", model: str = "sim-large"
) -> Any:
    """A deterministic local model. ``policy(messages, config)`` decides from what it is sent, nothing else; it
    returns text, a tool call, a list of tool calls, or ``(text, calls)``. ``.usd()`` is the money spent so far."""
    spent = [0.0]
    default = model

    @llm(name=name, provider="sim")
    def chat(
        messages: Messages, model: str = default, temperature: float = 0.0, max_tokens: int | None = None
    ) -> Any:
        r = policy(messages, {"model": model, "temperature": temperature, "max_tokens": max_tokens})
        text, calls = r if isinstance(r, tuple) else (r, []) if isinstance(r, str) else ("", r)
        calls = [calls] if isinstance(calls, dict) else calls
        finish = "tool_calls" if calls else "stop"
        if max_tokens is not None and len(text) > max_tokens * 4:
            text, finish = text[: max_tokens * 4], "length"
        usage = {"input_tokens": tokens(messages), "output_tokens": tokens([text, calls])}
        price = PRICING[model]
        spent[0] += (usage["input_tokens"] * price["input"] + usage["output_tokens"] * price["output"]) / 1e6
        return {"text": text, "tool_calls": calls, "finish_reason": finish, "usage": usage}

    chat.usd = lambda: spent[0]  # type: ignore[attr-defined]
    return chat


def loop(
    chat: Any, tools: Mapping[str, Callable[..., Any]], messages: Messages, steps: int = 12, **config: Any
) -> str:
    """The usual agent loop: ask, run the requested tools, append results, repeat until the model just talks."""
    for _ in range(steps):
        r = chat(messages, **config)
        messages.append({"role": "assistant", "content": r["text"], "tool_calls": r["tool_calls"]})
        if not r["tool_calls"]:
            return r["text"]
        for c in r["tool_calls"]:
            try:
                out = tools[c["name"]](**c["arguments"])
            except Exception as exc:
                out = {"error": f"{type(exc).__name__}: {exc}"}
            messages.append({"role": "tool", "name": c["name"], "content": out})
    return "I could not finish within the step limit."


def words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def rank(query: str, docs: Mapping[str, str], k: int = 3) -> list[dict[str, Any]]:
    """Keyword-overlap search. Ties keep the order of ``docs``."""
    q = words(query)
    scored = [(len(q & words(body + " " + key)) / max(1, len(q)), key, body) for key, body in docs.items()]
    hits = sorted((s for s in scored if s[0] > 0), key=lambda s: -s[0])[:k]
    return [{"id": key, "score": round(score, 3), "text": body} for score, key, body in hits]


async def ticks(n: int) -> None:
    """Give way to the event loop n times: a delay without wall-clock time, so interleavings are reproducible."""
    for _ in range(n):
        await asyncio.sleep(0)
