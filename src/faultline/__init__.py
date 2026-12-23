"""FAULTLINE: find where your AI agent went wrong."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

__version__ = "0.1.0"

from .sdk.api import (
    agent,
    artifact,
    call,
    current_span,
    handoff,
    in_context,
    llm,
    memory_read,
    memory_write,
    outcome,
    prompt_version,
    record_state,
    retrieval,
    span,
    task,
    tool,
    trace,
)  # fmt: skip
from .sdk.runtime import configure, flush
from .security.redaction import CapturePolicy

if TYPE_CHECKING:
    from .divergence import compare
    from .evaluation import evaluate, rules
    from .replay import replay

# Analysis engines load on first use, so importing the SDK stays cheap.
_LAZY = {
    "evaluate": "faultline.evaluation", "rules": "faultline.evaluation", "compare": "faultline.divergence",
    "replay": "faultline.replay", "inject_faults": "faultline.simulation",
}  # fmt: skip


def __getattr__(name: str) -> Any:
    if name in _LAZY:
        import importlib

        module = importlib.import_module(_LAZY[name])
        value = getattr(module, name)
        # `faultline.replay` is also a subpackage; keep the function on top.
        globals()[name] = value
        return value
    raise AttributeError(f"module 'faultline' has no attribute {name!r}")


__all__ = [
    "CapturePolicy", "agent", "artifact", "call", "compare", "configure", "current_span", "evaluate", "flush",
    "handoff", "in_context", "llm", "memory_read", "memory_write", "outcome", "prompt_version", "record_state", "replay",
    "retrieval", "rules", "span", "task", "tool", "trace",
]  # fmt: skip
