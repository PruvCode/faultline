"""Pydantic AI, as a capability that records and can be replayed.

    from pydantic_ai import Agent
    from faultline.integrations.pydantic_ai import FaultlineCapability

    agent = Agent("openai:gpt-5", capabilities=[FaultlineCapability(side_effects={"send_email"})])

Runs started with ``run`` and ``run_sync`` are covered. Streamed runs have not
been tested.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from pydantic import TypeAdapter
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelMessagesTypeAdapter, ModelResponse

from ..core.models import SpanKind
from ..sdk.api import call

_RESPONSE: TypeAdapter[ModelResponse] = TypeAdapter(ModelResponse)
_PER_RUN = frozenset({"timestamp", "run_id", "conversation_id", "model_id"})


@dataclass
class FaultlineCapability(AbstractCapability[Any]):
    side_effects: Collection[str] = ()
    """Tools that change the outside world."""
    local: Collection[str] = ()
    """Tools a counterfactual replay may run for real. See ``faultline.tool``."""

    async def wrap_model_request(self, ctx: Any, *, request_context: Any, handler: Any) -> ModelResponse:
        live: list[ModelResponse] = []

        # Recorded as Pydantic AI's own JSON, which it can read back.
        async def request(**_: Any) -> Any:
            live.append(await handler(request_context))
            return _RESPONSE.dump_python(live[0], mode="json")

        tools = [t.name for t in request_context.model_request_parameters.function_tools]
        options = {"provider": getattr(ctx.model, "system", None), "model": ctx.model.model_name}
        recorded = await call(
            SpanKind.LLM, "model", request, _options=options, tools=tools, settings=dict(request_context.model_settings or {}),
            messages=_stable(ModelMessagesTypeAdapter.dump_python(request_context.messages, mode="json")),
        )  # fmt: skip
        return live[0] if live else _RESPONSE.validate_python(recorded)

    async def wrap_tool_execute(self, ctx: Any, *, call: Any, tool_def: Any, args: Any, handler: Any) -> Any:
        async def execute(**_: Any) -> Any:
            return await handler(args)

        name = tool_def.name
        options = {"side_effect": name in self.side_effects, "local": name in self.local}
        return await _call(SpanKind.TOOL, name, execute, _options=options, **args)


_call = call  # the hook above has a parameter named ``call``


def _stable(v: Any) -> Any:
    """Without the fields that differ in every run, so that requests can be matched."""
    if isinstance(v, dict):
        return {k: _stable(x) for k, x in v.items() if k not in _PER_RUN}
    return [_stable(x) for x in v] if isinstance(v, list) else v
