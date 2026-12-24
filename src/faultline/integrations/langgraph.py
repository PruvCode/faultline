"""LangGraph and LangChain, through a callback handler.

    from faultline import trace
    from faultline.integrations.langgraph import FaultlineCallbackHandler

    with trace("support") as t:
        t.output = graph.invoke(state, config={"callbacks": [FaultlineCallbackHandler()]})

Callbacks can only observe. To replay a graph, also decorate the functions its
nodes call with ``@faultline.tool`` and ``@faultline.llm``; those are served from
the recording while the graph itself runs again.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler

from ..core.models import SpanKind
from ..sdk.api import SpanHandle
from ..sdk.context import span_var, trace_var
from ..sdk.runtime import runtime


class FaultlineCallbackHandler(BaseCallbackHandler):
    run_inline = True  # keep the order of events under async execution

    def __init__(self, *, side_effects: Collection[str] = ()) -> None:
        """``side_effects`` names the tools that change the outside world."""
        self.side_effects = frozenset(side_effects)
        self._open: dict[UUID, SpanHandle] = {}

    def _start(
        self, kind: SpanKind, name: str, inputs: Any, run_id: UUID, parent: UUID | None, **options: Any
    ) -> None:
        above = self._open.get(parent) if parent else None
        active = trace_var.get() or (above.active if above else None)
        if active is None:
            runtime.warn_once("LangChain callbacks are only recorded inside `with faultline.trace(...)`.")
            return
        token = span_var.set(above.span_id) if above else None
        try:
            self._open[run_id] = SpanHandle(active, kind, name, inputs, **options)
        finally:
            if token:
                span_var.reset(token)

    def _end(self, run_id: UUID, output: Any = None, error: BaseException | None = None) -> None:
        span = self._open.pop(run_id, None)
        if span is None:
            return
        if error is None:
            span.set_output(output)
        span.end(error)

    def on_chain_start(
        self, serialized: Any, inputs: Any, *, run_id: UUID, parent_run_id: UUID | None = None, **kw: Any
    ) -> None:
        self._start(SpanKind.TASK, _name(serialized, kw, "chain"), inputs, run_id, parent_run_id)

    def on_chain_end(self, outputs: Any, *, run_id: UUID, **_: Any) -> None:
        self._end(run_id, outputs)

    def on_chain_error(self, error: BaseException, *, run_id: UUID, **_: Any) -> None:
        self._end(run_id, error=error)

    def on_tool_start(self, serialized: Any, input_str: str, *, run_id: UUID, parent_run_id: UUID | None = None,
                      inputs: dict[str, Any] | None = None, **kw: Any) -> None:  # fmt: skip
        name = _name(serialized, kw, "tool")
        self._start(SpanKind.TOOL, name, inputs if inputs is not None else {"input": input_str}, run_id, parent_run_id,
                    side_effect=name in self.side_effects)  # fmt: skip

    def on_tool_end(self, output: Any, *, run_id: UUID, **_: Any) -> None:
        self._end(run_id, getattr(output, "content", output))

    def on_tool_error(self, error: BaseException, *, run_id: UUID, **_: Any) -> None:
        self._end(run_id, error=error)

    def on_retriever_start(
        self, serialized: Any, query: str, *, run_id: UUID, parent_run_id: UUID | None = None, **kw: Any
    ) -> None:
        self._start(
            SpanKind.RETRIEVAL, _name(serialized, kw, "retriever"), {"query": query}, run_id, parent_run_id
        )

    def on_retriever_end(self, documents: Any, *, run_id: UUID, **_: Any) -> None:
        self._end(run_id, list(documents))

    def on_retriever_error(self, error: BaseException, *, run_id: UUID, **_: Any) -> None:
        self._end(run_id, error=error)

    def on_chat_model_start(
        self, serialized: Any, messages: Any, *, run_id: UUID, parent_run_id: UUID | None = None, **kw: Any
    ) -> None:
        self._model(
            serialized,
            {"messages": [_message(m) for batch in messages for m in batch]},
            run_id,
            parent_run_id,
            kw,
        )

    def on_llm_start(
        self,
        serialized: Any,
        prompts: list[str],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kw: Any,
    ) -> None:
        self._model(serialized, {"prompts": prompts}, run_id, parent_run_id, kw)

    def _model(
        self, serialized: Any, inputs: dict[str, Any], run_id: UUID, parent: UUID | None, kw: dict[str, Any]
    ) -> None:
        meta = kw.get("metadata") or {}
        model = {"provider": meta.get("ls_provider"), "model": meta.get("ls_model_name"),
                 "config": {k: meta[f"ls_{k}"] for k in ("temperature", "max_tokens") if meta.get(f"ls_{k}") is not None}}  # fmt: skip
        self._start(SpanKind.LLM, _name(serialized, kw, "model"), inputs, run_id, parent, model=model)

    def on_llm_end(self, response: Any, *, run_id: UUID, **_: Any) -> None:
        span = self._open.get(run_id)
        first = response.generations[0][0] if response.generations and response.generations[0] else None
        message = getattr(first, "message", None)
        used = getattr(message, "usage_metadata", None)
        if span is not None and used:
            span.set_usage(
                input_tokens=used.get("input_tokens"), output_tokens=used.get("output_tokens"),
                cached_tokens=(used.get("input_token_details") or {}).get("cache_read"),
                reasoning_tokens=(used.get("output_token_details") or {}).get("reasoning"),
            )  # fmt: skip
        self._end(run_id, _message(message) if message is not None else getattr(first, "text", None))

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **_: Any) -> None:
        self._end(run_id, error=error)


def _name(serialized: Any, kw: dict[str, Any], default: str) -> str:
    return str(kw.get("name") or (serialized or {}).get("name") or default)


def _message(m: Any) -> Any:
    out = {"role": m.type, "content": m.content}
    if calls := getattr(m, "tool_calls", None):
        out["tool_calls"] = [{"name": c["name"], "args": c["args"]} for c in calls]
    return out
