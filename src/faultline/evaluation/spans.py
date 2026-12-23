"""Questions about recorded calls that rules and detectors both ask."""

from __future__ import annotations

import fnmatch
from collections.abc import Iterable, Sequence
from typing import Any

from ..core.canonical import Normalizer, dumps, fingerprint
from ..core.models import Span, SpanKind, Status, TraceBundle
from ..security.redaction import REDACTED

MISSING: Any = type("Missing", (), {"__repr__": lambda self: "<missing>", "__bool__": lambda self: False})()

# Fields that only label a transport attempt. Names such as message_id or
# event_id are kept: in tool arguments they usually say *what* is acted on, and
# dropping them would make different operations look like repeats.
_ARGUMENT_NOISE = Normalizer(
    volatile=(
        "idempotency_key",
        "nonce",
        "x-request-id",
        "tool_call_id",
        "toolu_id",
        "trace_id",
        "span_id",
    ),
    mask_generated_ids=False,
)
_RESULT_NOISE = Normalizer().extended(["usage"])


def get_path(value: Any, path: str) -> Any:
    """``get_path(v, "a.b.0.c")``; the empty path is the value itself."""
    for part in path.split(".") if path else ():
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.lstrip("-").isdigit() and -len(value) <= int(part) < len(value):
            value = value[int(part)]
        else:
            return MISSING
    return value


def leaves(value: Any) -> Iterable[Any]:
    """Every scalar inside ``value``."""
    stack = [value]
    while stack:
        v = stack.pop()
        if isinstance(v, dict):
            stack.extend(reversed(v.values()))
        elif isinstance(v, list):
            stack.extend(reversed(v))
        else:
            yield v


def is_opaque(value: Any) -> bool:
    """True when part of the value was redacted, truncated or not serializable,
    so two equal-looking records may stand for different real values."""
    stack = [value]
    while stack:
        v = stack.pop()
        if isinstance(v, dict):
            if "$repr" in v or "$cycle" in v:
                return True
            stack.extend(v.values())
        elif isinstance(v, list):
            stack.extend(v)
        elif isinstance(v, str) and REDACTED in v:
            return True
    return False


def equal(actual: Any, expected: Any) -> bool | None:
    """JSON equality. None: they differ only where the recording is opaque."""
    if isinstance(actual, dict) and "$repr" in actual or isinstance(actual, str) and REDACTED in actual:
        return True if actual == expected else None
    if isinstance(actual, dict) and isinstance(expected, dict):
        if actual.keys() != expected.keys():
            return False
        parts = [equal(actual[k], expected[k]) for k in actual]
    elif isinstance(actual, list) and isinstance(expected, list):
        if len(actual) != len(expected):
            return False
        parts = [equal(a, e) for a, e in zip(actual, expected, strict=True)]
    else:
        return dumps(actual) == dumps(expected)
    return False if False in parts else None if None in parts else True


def call_key(span: Span) -> str:
    """Identity of a request: same operation, same arguments."""
    return fingerprint([span.kind.value, span.name, _ARGUMENT_NOISE(span.input)])


def result_key(span: Span) -> str:
    """Identity of a result, ignoring timestamps and generated ids."""
    return fingerprint([span.status.value, _RESULT_NOISE(span.output), span.error and span.error.type])


def matches(name: str, pattern: str) -> bool:
    return name == pattern or fnmatch.fnmatchcase(name, pattern)


def calls(bundle: TraceBundle, pattern: str) -> list[Span]:
    """Tool and retrieval calls whose name equals or glob-matches ``pattern``."""
    return [s for s in bundle.tools if matches(s.name, pattern)]


def absence_unproven(bundle: TraceBundle) -> str | None:
    """Why "it is not in the trace" does not prove "it did not happen"."""
    if bundle.trace.dropped_events:
        return f"{bundle.trace.dropped_events} events were dropped while recording"
    if bundle.trace.status is Status.RUNNING:
        return "the trace has not ended"
    return None


def unmet_prerequisites(
    bundle: TraceBundle, first: str, then: Iterable[Span], same_args: Sequence[str] = ()
) -> tuple[list[Span], list[Span]]:
    """Calls in ``then`` with no earlier *successful* ``first`` call.

    Returns ``(violations, undecidable)``. A call is undecidable when the trace
    lacks an argument needed to tell which entity was checked or acted on.
    """
    finished: dict[str, int] = {}
    unidentified = None
    for s in calls(bundle, first):
        if s.status is not Status.OK or s.end_seq is None:
            continue
        key = _argument_values(s, same_args)
        if key is None:
            unidentified = min(s.end_seq, unidentified or s.end_seq)
        else:
            finished[key] = min(s.end_seq, finished.get(key, s.end_seq))
    violations: list[Span] = []
    undecidable: list[Span] = []
    for s in then:
        key = _argument_values(s, same_args)
        if key is None:
            any_first = min((*finished.values(), *([unidentified] if unidentified else [])), default=None)
            known_violation = any_first is None or any_first > s.start_seq
            (violations if known_violation else undecidable).append(s)
        elif key not in finished or finished[key] > s.start_seq:
            maybe = unidentified is not None and unidentified < s.start_seq
            (undecidable if maybe else violations).append(s)
    return violations, undecidable


def _argument_values(span: Span, names: Sequence[str]) -> str | None:
    values = [get_path(span.input, n) for n in names]
    if any(v is MISSING or is_opaque(v) for v in values):
        return None
    return dumps(values)


def failure_chain(bundle: TraceBundle) -> list[Span]:
    """Spans that the exception which ended the trace passed through, outermost
    first. Empty when the run did not end in an exception, or when the exception
    was raised outside every recorded span."""
    outcome = bundle.trace.outcome
    if bundle.trace.status is not Status.ERROR:
        return []
    text = outcome.detail if outcome.source == "exception" else None
    chain: list[Span] = []
    level = bundle.children.get(None, [])
    while True:
        failed = [s for s in level if s.status is Status.ERROR and s.error]
        if not failed:
            return chain
        last = max(failed, key=lambda s: s.end_seq or 0)
        assert last.error is not None
        if text is not None and not (
            text.startswith(f"{last.error.type}:") and last.error.message[:200] in text
        ):
            return chain
        chain.append(last)
        text = f"{last.error.type}: {last.error.message}"
        level = bundle.children.get(last.span_id, [])


def missing_model_data(bundle: TraceBundle, field: str) -> list[Span]:
    """Successful model calls that did not report ``usage`` or ``cost``.

    Failed requests are left out: providers rarely report or bill them.
    """
    out = []
    for s in bundle.of_kind(SpanKind.LLM):
        if field == "cost":
            known = s.cost is not None and s.cost.usd is not None
        else:
            known = s.usage is not None and s.usage.total is not None
        if not known and s.status is not Status.ERROR:
            out.append(s)
    return out
