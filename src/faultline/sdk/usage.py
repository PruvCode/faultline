"""Reads token usage out of provider responses, and estimates cost.

Provider formats: OpenAI Chat Completions and Responses, Anthropic Messages.
FAULTLINE ships no price list: prices change, and a stale table would present
wrong numbers as facts. Costs are estimated only from prices you configure.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict

from ..core.models import Cost, Usage


class Price(BaseModel):
    """US dollars per million tokens."""

    model_config = ConfigDict(extra="forbid")

    input: float
    output: float
    cached_input: float | None = None


def _int(m: Any, *keys: str) -> int | None:
    for k in keys:
        if isinstance(m, Mapping):
            v = m.get(k)
            if isinstance(v, int) and not isinstance(v, bool):
                return v
    return None


def _stream_usage(chunks: list[Any]) -> dict[str, Any]:
    """Streams report usage in their last chunk, or (Anthropic) input counts first
    and output counts at the end. Later counts replace earlier ones."""
    out: dict[str, Any] = {}
    for c in chunks:
        if isinstance(c, Mapping):
            for holder in (c.get("message"), c.get("response"), c):
                u = holder.get("usage") if isinstance(holder, Mapping) else None
                if isinstance(u, Mapping):
                    out.update({k: v for k, v in u.items() if v is not None})
    return out


def extract_usage(output: Any) -> Usage | None:
    if isinstance(output, list):
        output = {"usage": _stream_usage(output)}
    u = output.get("usage") if isinstance(output, Mapping) else None
    if not isinstance(u, Mapping):
        return None
    inp = _int(u, "input_tokens", "prompt_tokens")
    cached = _int(u.get("prompt_tokens_details"), "cached_tokens")
    if cached is None:
        cached = _int(u.get("input_tokens_details"), "cached_tokens")
    if cached is None:
        cached = _int(u, "cached_tokens")
    anthropic_read = _int(u, "cache_read_input_tokens")
    if anthropic_read is not None:
        # Anthropic reports uncached, cache-read and cache-write input apart.
        cached = anthropic_read
        inp = (inp or 0) + anthropic_read + (_int(u, "cache_creation_input_tokens") or 0)
    reasoning = _int(u.get("completion_tokens_details"), "reasoning_tokens")
    if reasoning is None:
        reasoning = _int(u.get("output_tokens_details"), "reasoning_tokens", "thinking_tokens")
    if reasoning is None:
        reasoning = _int(u, "reasoning_tokens")
    usage = Usage(
        input_tokens=inp, output_tokens=_int(u, "output_tokens", "completion_tokens"),
        cached_tokens=cached, reasoning_tokens=reasoning,
    )  # fmt: skip
    return usage if usage.model_dump(exclude_none=True) else None


def estimate_cost(model: str | None, usage: Usage | None, pricing: Mapping[str, Any]) -> Cost:
    price = pricing.get(model or "")
    if price is None or usage is None or usage.total is None:
        return Cost()
    p = price if isinstance(price, Price) else Price.model_validate(price)
    cached = min(usage.cached_tokens or 0, usage.input_tokens or 0)
    fresh = (usage.input_tokens or 0) - cached
    rate = p.input if p.cached_input is None else p.cached_input
    usd = (fresh * p.input + cached * rate + (usage.output_tokens or 0) * p.output) / 1e6
    return Cost(usd=usd, source="estimated")


MODEL_CONFIG_KEYS = (
    "temperature", "top_p", "top_k", "max_tokens", "max_completion_tokens", "max_output_tokens", "seed", "stop",
    "frequency_penalty", "presence_penalty", "tool_choice", "response_format", "reasoning_effort",
)  # fmt: skip


def model_config_of(request: Any) -> dict[str, Any]:
    if not isinstance(request, Mapping):
        return {}
    return {k: request[k] for k in MODEL_CONFIG_KEYS if request.get(k) is not None}
