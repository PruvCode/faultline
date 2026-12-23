"""Rule factories. Each returns a ``Rule`` for ``evaluate``.

Every rule answers pass, fail, unknown (the trace lacks the data to decide) or
error (the rule itself could not run). Tool names may use ``*`` wildcards, and
"tools" include retrieval calls. Paths into values look like ``a.b.0.c``.
"""

from __future__ import annotations

import contextlib
import importlib
import math
import re
import sqlite3
import time
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

from jsonschema import Draft202012Validator, SchemaError
from jsonschema.validators import validator_for
from pydantic import Field
from referencing.jsonschema import EMPTY_REGISTRY

from ..core.canonical import dumps, fingerprint
from ..core.errors import ConfigError
from ..core.models import OutcomeStatus, RuleResult, Span, SpanKind, Status, TraceBundle
from ..core.values import snapshot
from .engine import Check, Decided, rule, verdict
from .spans import (
    MISSING,
    absence_unproven,
    call_key,
    calls,
    equal,
    failure_chain,
    get_path,
    is_opaque,
    matches,
    missing_model_data,
    unmet_prerequisites,
)

Count = Annotated[int, Field(ge=0, strict=True)]
Amount = Annotated[float, Field(ge=0)]
NoneType = type(None)
SQL_TIME_LIMIT_S = 5.0


# -- results --------------------------------------------------------------------


def _output(b: TraceBundle, path: str) -> Any:
    out = b.trace.output
    # Null can mean "returned None" or "never recorded". Only runners that saw
    # the agent return can tell, and they say so in the metadata.
    if out is None and not b.trace.metadata.get("agent_returned"):
        if b.trace.status is Status.ERROR:
            raise Decided(verdict("fail", "The run ended with an error before it produced an output"))
        raise Decided(verdict("unknown", "The trace has no recorded output (set trace.output)"))
    value = get_path(out, path)
    if value is MISSING:
        if is_opaque(out):
            raise Decided(verdict("unknown", f"{path!r} is not visible in the recorded output"))
        raise Decided(verdict("fail", f"The output has no value at {path!r}", measured=out))
    return value


def _where(path: str) -> str:
    return f"Output {path!r}" if path else "The output"


def _compare(actual: Any, expected: Any, what: str, spans: list[Span] | None = None) -> RuleResult:
    same = equal(actual, expected)
    if same is None:
        return verdict("unknown", f"{what} was redacted or not fully recorded", expected=expected,
                       measured=actual, spans=spans or [])  # fmt: skip
    message = f"{what} is as expected" if same else f"{what} differs from the expected value"
    return verdict("pass" if same else "fail", message, expected=expected, measured=actual, spans=spans or [])


@rule(literal=(dict, list, NoneType))
def output_equals(expected: Any, path: str = "") -> Check:
    """The final output (or the value at path) equals expected. 1 equals 1.0."""
    want = snapshot(expected)[0]
    return lambda b: _compare(_output(b, path), want, _where(path))


@rule(literal=(dict,))
def output_schema(schema: dict[str, Any], path: str = "") -> Check:
    """The final output is valid under a JSON Schema. Remote $ref is not followed."""
    cls = validator_for(schema, default=Draft202012Validator)
    try:
        cls.check_schema(schema)
    except SchemaError as exc:
        raise ConfigError(f"Rule 'output_schema': invalid schema: {exc.message}") from None
    validator = cls(schema, registry=EMPTY_REGISTRY)

    def check(b: TraceBundle) -> RuleResult:
        value = _output(b, path)
        errors = [f"{e.json_path}: {e.message}" for _, e in zip(range(5), validator.iter_errors(value))]  # noqa: B905
        if errors and is_opaque(value):
            return verdict("unknown", f"{_where(path)} was redacted or not fully recorded: {errors[0]}")
        if errors:
            return verdict("fail", "; ".join(errors), measured=value)
        return verdict("pass", f"{_where(path)} matches the schema")

    return check


@rule()
def output_number(path: str, expected: float, abs_tol: Amount = 0.0, rel_tol: Amount = 1e-9) -> Check:
    """The output holds a number within tolerance of expected."""

    def check(b: TraceBundle) -> RuleResult:
        value = _output(b, path)
        if is_opaque(value):
            return verdict("unknown", f"{_where(path)} was redacted", expected=expected)
        if isinstance(value, bool) or not isinstance(value, int | float):
            return verdict("fail", f"{_where(path)} is not a number", expected=expected, measured=value)
        ok = math.isclose(value, expected, abs_tol=abs_tol, rel_tol=rel_tol)
        message = f"{_where(path)} is {value}, expected {expected}"
        return verdict("pass" if ok else "fail", message, expected=expected, measured=value)

    return check


@rule()
def output_matches(regex: str, path: str = "") -> Check:
    """A regular expression is found in the output text."""
    try:
        pattern = re.compile(regex)
    except re.error as exc:
        raise ConfigError(f"Rule 'output_matches': invalid regular expression: {exc}") from None

    def check(b: TraceBundle) -> RuleResult:
        value = _output(b, path)
        found = pattern.search(value if isinstance(value, str) else dumps(value))
        if found:
            return verdict("pass", f"{_where(path)} matches", expected=regex, measured=found.group(0))
        status = "unknown" if is_opaque(value) else "fail"
        return verdict(status, f"{_where(path)} does not match", expected=regex, measured=value)  # type: ignore[arg-type]

    return check


@rule()
def outcome_success() -> Check:
    """The run was recorded as successful, by the application or an earlier check."""

    def check(b: TraceBundle) -> RuleResult:
        o = b.trace.outcome
        detail = f": {o.detail}" if o.detail else ""
        if o.status is OutcomeStatus.SUCCESS:
            return verdict("pass", f"Recorded as success{detail}")
        if o.status is OutcomeStatus.FAILURE:
            return verdict("fail", f"Recorded as failure{detail}")
        return verdict("unknown", "The run did not record an outcome (call trace.outcome())")

    return check


@rule()
def no_unhandled_errors() -> Check:
    """No exception escaped the run. Errors the agent caught are allowed."""

    def check(b: TraceBundle) -> RuleResult:
        escaped = [s for s in b.spans if s.error and s.error.handled is False]
        if b.trace.status is Status.ERROR:
            detail = b.trace.outcome.detail or "no details recorded"
            return verdict("fail", f"The run ended with an error: {detail}", spans=failure_chain(b)[-1:])
        if escaped:
            assert escaped[0].error is not None
            return verdict("fail", f"Unhandled {escaped[0].error.type} in {escaped[0].name}", spans=escaped)
        if b.trace.status is not Status.OK:
            return verdict("unknown", f"The trace is {b.trace.status}; its end was not recorded")
        return verdict("pass", "The run ended without an unhandled error")

    return check


# -- process --------------------------------------------------------------------


@rule()
def require_tool(name: str, min_calls: Annotated[int, Field(ge=1, strict=True)] = 1) -> Check:
    """The tool was called at least min_calls times, whatever the result."""

    def check(b: TraceBundle) -> RuleResult:
        found = calls(b, name)
        enough = len(found) >= min_calls
        gap = absence_unproven(b)
        message = f"{name} was called {len(found)} times, at least {min_calls} required"
        if not enough and gap:
            return verdict("unknown", f"{message}, but {gap}", expected=min_calls, measured=len(found))
        return verdict(
            "pass" if enough else "fail", message, expected=min_calls, measured=len(found), spans=found
        )

    return check


@rule()
def forbid_tool(name: str) -> Check:
    """The tool was never called, not even unsuccessfully."""

    def check(b: TraceBundle) -> RuleResult:
        found = calls(b, name)
        if found:
            return verdict(
                "fail", f"{name} was called {len(found)} times", expected=0, measured=len(found), spans=found
            )
        gap = absence_unproven(b)
        return verdict(
            "unknown" if gap else "pass", f"No recorded call to {name}{f', but {gap}' if gap else ''}"
        )

    return check


@rule(literal=(list,))
def tool_order(names: list[str]) -> Check:
    """The tools were called in this relative order; other calls may come between.

    One matching sequence is enough. Use before for a strict prerequisite.
    """
    if not names:
        raise ConfigError("Rule 'tool_order': give at least one tool name")

    def check(b: TraceBundle) -> RuleResult:
        matched: list[Span] = []
        for s in b.tools:
            if len(matched) < len(names) and matches(s.name, names[len(matched)]):
                matched.append(s)
        actual = [s.name for s in b.tools]
        if len(matched) == len(names):
            return verdict("pass", "Tools were called in order", expected=names, spans=matched)
        after = f" after {names[len(matched) - 1]}" if matched else ""
        message = f"No call to {names[len(matched)]}{after}"
        gap = absence_unproven(b)
        if gap:
            return verdict("unknown", f"{message}, but {gap}", expected=names, measured=actual)
        return verdict("fail", message, expected=names, measured=actual, spans=matched)

    return check


@rule()
def before(first: str, then: str, same_args: list[str] | None = None) -> Check:
    """Every call to then started after a successful call to first had finished.

    With same_args, the two calls must also agree on those arguments, so that
    verifying customer A does not permit an operation on customer B.
    """

    def check(b: TraceBundle) -> RuleResult:
        targets = calls(b, then)
        gap = absence_unproven(b)
        if not targets:
            message = f"{then} was not called"
            return verdict("unknown" if gap else "pass", f"{message}, but {gap}" if gap else message)
        violations, undecidable = unmet_prerequisites(b, first, targets, same_args or [])
        match = f" with the same {', '.join(same_args)}" if same_args else ""
        if violations and not gap:
            tried = [s for s in calls(b, first) if s.start_seq < violations[0].start_seq]
            why = f"{then} ran without an earlier successful {first}{match}"
            if tried:
                why += f" ({len(tried)} earlier {first} calls did not qualify)"
            return verdict("fail", why, spans=[*violations, *tried], measured=len(violations), expected=0)
        if violations or undecidable:
            reason = gap or f"the arguments {same_args} are not visible on every call"
            return verdict("unknown", f"Cannot confirm {first} before {then}{match}: {reason}",
                           spans=violations or undecidable)  # fmt: skip
        return verdict("pass", f"Every {then} call followed a successful {first}{match}", spans=targets)

    return check


@rule()
def require_success(tool: str) -> Check:
    """At least one call to the tool succeeded. Earlier failed attempts are allowed."""

    def check(b: TraceBundle) -> RuleResult:
        found = calls(b, tool)
        good = [s for s in found if s.status is Status.OK]
        if good:
            return verdict("pass", f"{len(good)} of {len(found)} calls to {tool} succeeded", spans=good)
        message = (
            f"{tool} was called {len(found)} times and never succeeded" if found else f"{tool} was not called"
        )
        gap = absence_unproven(b)
        return verdict("unknown" if gap else "fail", f"{message}, but {gap}" if gap else message, spans=found)

    return check


@rule(literal=(list,))
def no_duplicate_side_effects(key_args: list[str] | None = None) -> Check:
    """No side effect succeeded twice for the same request.

    Requests are the same when their arguments are equal, or, with key_args, when
    those arguments are. Retrying after a failed attempt is not a duplicate. Only
    tools recorded with side_effect=True are considered.
    """

    def identity(s: Span) -> tuple[str, bool]:
        values = [get_path(s.input, k) for k in key_args or []]
        if values and MISSING not in values:
            return fingerprint([s.name, values]), is_opaque(values)
        return call_key(s), is_opaque(s.input)

    def check(b: TraceBundle) -> RuleResult:
        groups: dict[str, list[Span]] = defaultdict(list)
        hidden = set()
        for s in b.tools:
            if s.side_effect and s.status is Status.OK:
                key, opaque = identity(s)
                groups[key].append(s)
                if opaque:
                    hidden.add(key)
        repeated = {k: g for k, g in groups.items() if len(g) > 1}
        sure = [g for k, g in repeated.items() if k not in hidden]
        if sure:
            names = ", ".join(sorted({f"{g[0].name} ({len(g)} times)" for g in sure}))
            return verdict(
                "fail", f"Repeated for the same request: {names}", spans=[s for g in sure for s in g]
            )
        if repeated:
            return verdict("unknown", "Possible duplicates, but the arguments were redacted or not fully recorded",
                           spans=[s for g in repeated.values() for s in g])  # fmt: skip
        gap = absence_unproven(b)
        message = f"{len(groups)} successful side effects, none repeated"
        return verdict("unknown" if gap else "pass", f"{message}, but {gap}" if gap else message)

    return check


# -- budgets --------------------------------------------------------------------


def _budget(
    label: str, value: float | None, limit: float, gap: str | None, allow_unknown: bool, spans: list[Span]
) -> RuleResult:
    """``value`` is a lower bound when ``gap`` says some of the data is missing."""
    if value is not None and value > limit:
        return verdict(
            "fail", f"{label}: {value:g} is over the limit of {limit:g}", expected=limit, measured=value
        )
    if gap:
        if allow_unknown:
            return verdict("pass", f"{label}: accepted without a measurement (allow_unknown): {gap}",
                           expected=limit, measured=value, spans=spans)  # fmt: skip
        return verdict("unknown", f"{label}: {gap}", expected=limit, measured=value, spans=spans)
    return verdict("pass", f"{label}: {value:g} of {limit:g}", expected=limit, measured=value)


def _model_gap(b: TraceBundle, field: str) -> tuple[str | None, list[Span]]:
    if not b.llms:
        return "no model call was recorded", []
    missing = missing_model_data(b, field)
    if missing:
        return f"{len(missing)} of {len(b.llms)} model calls did not report {field}", missing
    known = [s for s in b.llms if (s.usage if field == "usage" else s.cost and s.cost.usd is not None)]
    return absence_unproven(b) or (None if known else f"no model call reported {field}"), []


@rule()
def max_tokens(limit: Count, allow_unknown: bool = False) -> Check:
    """Input plus output tokens reported by the provider stay within limit."""

    def check(b: TraceBundle) -> RuleResult:
        gap, spans = _model_gap(b, "usage")
        return _budget("Tokens", b.totals.total_tokens, limit, gap, allow_unknown, spans)

    return check


@rule()
def max_cost(usd: Amount, allow_unknown: bool = False) -> Check:
    """Total model cost in US dollars, as billed or estimated from configured prices."""

    def check(b: TraceBundle) -> RuleResult:
        gap, spans = _model_gap(b, "cost")
        label = f"Cost in USD ({b.totals.cost_source})"
        return _budget(label, b.totals.cost_usd, usd, gap, allow_unknown, spans)

    return check


@rule()
def max_latency_ms(limit: Amount, allow_unknown: bool = False) -> Check:
    """Wall-clock duration of the whole run, in milliseconds."""

    def check(b: TraceBundle) -> RuleResult:
        gap = None if b.trace.duration_ms is not None else "the duration was not recorded"
        return _budget("Latency in ms", b.trace.duration_ms, limit, gap, allow_unknown, [])

    return check


@rule()
def max_tool_calls(n: Count, tool: str | None = None, allow_unknown: bool = False) -> Check:
    """At most n tool calls, in total or for one tool. Each retry counts."""

    def check(b: TraceBundle) -> RuleResult:
        found = calls(b, tool) if tool else b.tools
        label = f"Calls to {tool}" if tool else "Tool calls"
        result = _budget(label, len(found), n, absence_unproven(b), allow_unknown, [])
        return result.model_copy(update={"span_ids": [s.span_id for s in found[n:]]})

    return check


# -- application state ------------------------------------------------------------


@rule()
def state_equals(name: str, path: str, expected: Any) -> Check:
    """The last recorded snapshot of a state (record_state) has this value at path."""
    want = snapshot(expected)[0]

    def check(b: TraceBundle) -> RuleResult:
        found = [s for s in b.of_kind(SpanKind.STATE) if s.name == name]
        if not found:
            return verdict("unknown", f"State {name!r} was never recorded", expected=want)
        last = found[-1]
        value = get_path(last.output, path)
        if value is MISSING:
            return verdict("fail", f"State {name!r} has no value at {path!r}", expected=want, spans=[last])
        return _compare(value, want, f"State {name}.{path}" if path else f"State {name}", [last])

    return check


_READ_ACTIONS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
    sqlite3.SQLITE_RECURSIVE,
}


@rule()
def sqlite_query(db_path: str, query: str, expected: Any) -> Check:
    """A SELECT on a SQLite file returns expected. The file is opened read-only.

    expected is one value, a flat list (one column or one row), or a list of rows.
    """
    if not re.match(r"\s*(select|with)\b", query, re.IGNORECASE):
        raise ConfigError("Rule 'sqlite_query': only SELECT queries are allowed")
    want = snapshot(expected)[0]

    def authorize(action: int, arg1: str | None, arg2: str | None, *_: Any) -> int:
        blocked = action not in _READ_ACTIONS or (arg2 or "").lower() == "load_extension"
        return sqlite3.SQLITE_DENY if blocked else sqlite3.SQLITE_OK

    def check(b: TraceBundle) -> RuleResult:
        path = Path(db_path).resolve()
        if not path.is_file():
            raise FileNotFoundError(f"no database at {path}")
        with contextlib.closing(sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True)) as db:
            db.set_authorizer(authorize)
            deadline = time.monotonic() + SQL_TIME_LIMIT_S
            db.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)
            rows = [list(r) for r in db.execute(query)]
        value: Any = snapshot(rows)[0]
        if not isinstance(want, list):
            value = value[0][0] if len(value) == 1 and len(value[0]) == 1 else value
        elif want and not any(isinstance(x, list) for x in want):
            if all(len(r) == 1 for r in value):
                value = [r[0] for r in value]
            elif len(value) == 1:
                value = value[0]
        return _compare(value, want, "The query result")

    return check


def _confined(path: str, root: str) -> Path:
    base = Path(root).resolve()
    full = (base / path).resolve()
    if not full.is_relative_to(base):
        raise PermissionError(f"{path!r} is outside {str(base)!r}")
    return full


@rule()
def file_exists(path: str, root: str = ".") -> Check:
    """A file exists under root. Paths that leave root, also by symlink, are refused."""

    def check(b: TraceBundle) -> RuleResult:
        full = _confined(path, root)
        return verdict(
            "pass" if full.is_file() else "fail", f"{path} {'exists' if full.is_file() else 'is missing'}"
        )

    return check


@rule()
def file_contains(path: str, text: str, root: str = ".") -> Check:
    """A file under root contains the given text."""

    def check(b: TraceBundle) -> RuleResult:
        full = _confined(path, root)
        if not full.is_file():
            return verdict("fail", f"{path} is missing", expected=text)
        found = text in full.read_text(encoding="utf-8", errors="replace")
        return verdict(
            "pass" if found else "fail", f"{path} {'contains' if found else 'lacks'} the text", expected=text
        )

    return check


# -- custom -----------------------------------------------------------------------


@rule()
def python(fn: Callable[..., Any] | str) -> Check:
    """Your own check: a function, or "module:function", that takes the TraceBundle.

    It returns a bool, (bool, message), a RuleResult, or None for unknown.
    """
    target = _import(fn) if isinstance(fn, str) else fn

    def check(b: TraceBundle) -> RuleResult:
        result = target(b)
        if isinstance(result, RuleResult):
            return result
        ok, message = result if isinstance(result, tuple) else (result, "")
        if ok is None:
            return verdict("unknown", message or "The check could not decide")
        if not isinstance(ok, bool):
            raise TypeError(
                f"a python rule must return bool, tuple, RuleResult or None, not {type(ok).__name__}"
            )
        return verdict(
            "pass" if ok else "fail", message or f"{getattr(target, '__name__', 'check')} returned {ok}"
        )

    return check


def _import(reference: str) -> Callable[..., Any]:
    module, _, name = reference.partition(":")
    try:
        target = getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError, ValueError) as exc:
        raise ConfigError(
            f"Rule 'python': cannot load {reference!r}: {exc}", hint='Write it as "package.module:function".'
        ) from None
    if not callable(target):
        raise ConfigError(f"Rule 'python': {reference!r} is not callable")
    return target  # type: ignore[no-any-return]


__all__ = [
    "before", "file_contains", "file_exists", "forbid_tool", "max_cost", "max_latency_ms", "max_tokens",
    "max_tool_calls", "no_duplicate_side_effects", "no_unhandled_errors", "outcome_success", "output_equals",
    "output_matches", "output_number", "output_schema", "python", "require_success", "require_tool", "sqlite_query",
    "state_equals", "tool_order",
]  # fmt: skip
