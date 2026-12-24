"""The failure detectors.

A detector reports only what the trace shows. When a pattern has an innocent
reading that the trace cannot rule out (polling, a retry that worked, a read
after a write) it stays silent, and its ``limitations`` say what it can miss.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any

from jsonschema import Draft202012Validator
from referencing.jsonschema import EMPTY_REGISTRY

from ..core.canonical import Normalizer, dumps, fingerprint
from ..core.models import (
    ErrorCategory,
    OutcomeStatus,
    Severity,
    Span,
    SpanKind,
    Status,
    TraceBundle,
)  # fmt: skip
from ..evaluation.spans import (
    MISSING,
    absence_unproven,
    call_key,
    calls,
    failure_chain,
    get_path,
    is_opaque,
    leaves,
    unmet_prerequisites,
)
from .engine import Context, Hit, detector, informative
from .text import (
    claims,
    decode,
    finish_reason,
    mentions,
    prose,
    requested_format,
    response_text,
    words,
)  # fmt: skip

_OPAQUE_NOTE = "Calls whose arguments were redacted or not serializable are never treated as equal."


# -- shared helpers ------------------------------------------------------------------


def _short(value: Any, limit: int = 160) -> str:
    text = value if isinstance(value, str) else dumps(value)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _show(s: Span) -> str:
    return f"{s.name}({_short(s.input)})"


def _error(s: Span) -> str:
    return f"{s.name}: {s.error.type}: {_short(s.error.message)}" if s.error else f"{s.name}: failed"


def _category(s: Span) -> ErrorCategory | None:
    return s.error.category if s.status is Status.ERROR and s.error else None


def _impact(b: TraceBundle) -> Severity:
    """Weight of a problem the agent may have worked around."""
    if b.trace.status is Status.ERROR or b.trace.outcome.status is OutcomeStatus.FAILURE:
        return "high"
    return "low" if b.trace.outcome.status is OutcomeStatus.SUCCESS else "medium"


def _by_name(spans: Iterable[Span]) -> dict[str, list[Span]]:
    out: dict[str, list[Span]] = defaultdict(list)
    for s in spans:
        out[s.name].append(s)
    return out


def _in_loops(ctx: Context) -> set[str]:
    return {s.span_id for loop in ctx.loops for s in loop.spans}


# -- repetition ------------------------------------------------------------------------


@detector(
    remediation="Give the loop a step limit, and stop or change strategy when a step returns what it returned before.",
    limitations="Only exact cycles are found: a loop that varies its arguments, for example by rephrasing a query, is "
    f"missed. Waiting for a change that never came looks the same as a loop. {_OPAQUE_NOTE}",
)
def infinite_loop(ctx: Context) -> Iterator[Hit]:
    """The same cycle of operations repeated with identical arguments and results."""
    last_seq = max((s.start_seq for s in ctx.operations), default=0)
    for loop in ctx.loops:
        cycle = loop.spans[: loop.period]
        never_left = loop.spans[-1].start_seq >= last_seq
        names = " -> ".join(s.name for s in cycle)
        yield Hit(
            "high" if never_left or _impact(ctx.bundle) == "high" else "medium",
            f"{names} repeated {loop.cycles} times without progress",
            f"The agent ran the same {loop.period}-step cycle {loop.cycles} times in a row. Arguments and results were "
            "identical every time, so no cycle could have learned anything new."
            + (" The run ended while still in the loop." if never_left else ""),
            [_show(s) for s in cycle],
            loop.spans,
            "high" if loop.cycles > ctx.config.loop_min_cycles + 1 else "medium",
        )


@detector(
    remediation="Keep earlier results in the agent's context, or cache reads. Make writes idempotent with a request key.",
    limitations="A second identical call can be deliberate, for example buying the same item twice. Writes by tools that "
    f"are not marked side_effect=True are only guessed from the tool name. {_OPAQUE_NOTE}",
)
def repeated_tool_calls(ctx: Context) -> Iterator[Hit]:
    """A tool was called again with the same arguments and nothing could have changed."""
    looped = _in_loops(ctx)
    for group in ctx.redundant_groups:
        if group[0].kind is SpanKind.RETRIEVAL or group[0].span_id in looped:
            continue
        yield Hit(
            "medium" if len(group) > 2 else "low",
            f"{group[0].name} was called {len(group)} times with the same arguments",
            "Each call returned the same result, and no write was recorded between them, so the later calls "
            "added cost and latency but no information.",
            [f"{len(group)} x {_show(group[0])}", f"result each time: {_short(group[0].output)}"],
            group,
            "high" if len(group) > 2 else "medium",
        )
    effects = [s for s in ctx.bundle.tools if s.side_effect and s.status is Status.OK]
    for spans in _by_name(effects).values():
        for group in _runs(spans, ctx.call_keys):
            same_result = len({ctx.result_keys[s.span_id] for s in group}) == 1
            has_arguments = next(iter(leaves(group[0].input)), None) is not None
            if not has_arguments and not (same_result and informative(group[0])):
                continue
            yield Hit(
                "high",
                f"Side effect {group[0].name} was performed {len(group)} times for the same request",
                "Every one of these calls succeeded with identical arguments, so the effect may have been applied more "
                "than once.",
                [f"{_show(s)} -> {_short(s.output)}" for s in group],
                group,
                "medium" if informative(group[0]) else "low",
            )


def _runs(spans: Sequence[Span], keys: Mapping[str, str]) -> Iterator[list[Span]]:
    """Stretches of two or more neighbours with equal keys. A different call to the
    same tool in between (on, off, on) means the repetition was needed."""
    run: list[Span] = []
    for s in spans:
        if run and keys[s.span_id] != keys[run[-1].span_id]:
            if len(run) > 1:
                yield run
            run = []
        run.append(s)
    if len(run) > 1:
        yield run


@detector(
    remediation="Retry only errors that can go away, with exponential backoff and a small limit, then fail clearly.",
    limitations="Retries are recognised by identical arguments. Whether backoff was used is not judged. "
    + _OPAQUE_NOTE,
)
def retry_storm(ctx: Context) -> Iterator[Hit]:
    """One request failed again and again without a success in between."""
    permanent = {ErrorCategory.PERMISSION, ErrorCategory.INVALID_ARGUMENTS}
    for group in ctx.requests.values():
        streak: list[Span] = []
        for s in (*group, None):
            if s is not None and s.status is Status.ERROR:
                streak.append(s)
                continue
            hopeless = bool(streak) and all(_category(x) in permanent for x in streak)
            limit = ctx.config.permanent_retry_failures if hopeless else ctx.config.retry_storm_failures
            if len(streak) >= limit:
                recovered = s is not None and s.status is Status.OK
                kinds = Counter(x.error.type for x in streak if x.error)
                why = (
                    "This kind of error does not go away when the same request is repeated."
                    if hopeless
                    else "Repeating at this rate adds load to a dependency that is already failing."
                )
                yield Hit(
                    "low" if recovered else "high" if hopeless or _impact(ctx.bundle) == "high" else "medium",
                    f"{streak[0].name} failed {len(streak)} times in a row for the same request",
                    f"{why} {'The request finally succeeded.' if recovered else 'It never succeeded.'}",
                    [_show(streak[0]), *(f"{n} x {kind}" for kind, n in kinds.most_common())],
                    streak,
                    "high",
                )
            streak = []


@detector(
    remediation="Reuse the first result, or tell the model which searches it has already made.",
    limitations="Queries are compared by their words, not by meaning, so paraphrases are missed.",
)
def redundant_search(ctx: Context) -> Iterator[Hit]:
    """The same query was searched again and returned the same results."""
    looped = _in_loops(ctx)
    groups: dict[str, list[Span]] = defaultdict(list)
    for s in ctx.bundle.of_kind(SpanKind.RETRIEVAL):
        if s.status is Status.OK and s.span_id not in looped and not is_opaque(s.input):
            groups[fingerprint([s.name, _loose(s.input)])].append(s)
    for found in groups.values():
        if len({ctx.result_keys[s.span_id] for s in found}) > 1:
            continue
        epochs: dict[tuple[int, str], list[Span]] = defaultdict(list)
        for s in found:
            epochs[ctx.writes_before[s.span_id], ctx.agent_of[s.span_id]].append(s)
        for group in epochs.values():
            if len(group) > 1:
                yield Hit(
                    "medium" if len(group) > 2 else "low",
                    f"{group[0].name} repeated the same search {len(group)} times",
                    "The queries differ at most in case, spacing or punctuation, and every search returned the same "
                    "results.",
                    [_show(s) for s in group[:5]],
                    group,
                    "high",
                )


def _loose(v: Any) -> Any:
    if isinstance(v, str):
        return " ".join(words(v)) or v
    if isinstance(v, dict):
        return {k: _loose(x) for k, x in v.items()}
    return [_loose(x) for x in v] if isinstance(v, list) else v


@detector(
    remediation="Reuse the first response, or cache by request.",
    limitations="Sampling the same prompt several times on purpose is not reported when the answers differ or the "
    f"requests overlapped, so duplicates with varying answers are missed too. {_OPAQUE_NOTE}",
)
def duplicate_model_request(ctx: Context) -> Iterator[Hit]:
    """An identical model request was sent again after it had already been answered."""
    for group in ctx.requests.values():
        ok = [s for s in group if s.kind is SpanKind.LLM and s.status is Status.OK]
        sequential = [
            s for i, s in enumerate(ok) if i == 0 or (ok[i - 1].end_seq or s.start_seq) < s.start_seq
        ]
        if len(sequential) < 2 or len({ctx.agent_of[s.span_id] for s in sequential}) > 1:
            continue
        same = len({ctx.result_keys[s.span_id] for s in sequential}) == 1
        temperature = sequential[0].model.config.get("temperature") if sequential[0].model else None
        if same or temperature == 0:
            yield Hit(
                "medium" if len(sequential) > 2 else "low",
                f"{sequential[0].name} sent an identical request {len(sequential)} times",
                "The request had already been answered"
                + (" with the same response." if same else ", and temperature 0 asks for the same answer."),
                [f"{len(sequential)} x {_show(sequential[0])}"],
                sequential,
                "high" if same else "medium",
            )


# -- context ------------------------------------------------------------------------------

_BLOCK_CHARS = 200
_REPEATED_CHARS = 2000
_REPEATED_SHARE = 0.3


@detector(
    remediation="Summarise or drop old messages, trim tool results, and include each document once.",
    limitations="Large context is not wrong in itself. The limit is a setting (max_context_tokens), not the model's "
    "real window. Without reported usage, tokens are estimated as characters / 4.",
)
def excessive_context(ctx: Context) -> Iterator[Hit]:
    """A model request was very large, or carried the same text several times."""
    limit = ctx.config.max_context_tokens
    large: list[tuple[int, bool, Span]] = []
    bloated: list[tuple[int, float, Span]] = []
    for s in ctx.bundle.llms:
        reported = s.usage.input_tokens if s.usage else None
        tokens = reported if reported is not None else len(dumps(s.input)) // 4
        if tokens > limit:
            large.append((tokens, reported is not None, s))
        blocks = Counter(x for x in leaves(s.input) if isinstance(x, str) and len(x) >= _BLOCK_CHARS)
        repeated = sum(len(x) * (n - 1) for x, n in blocks.items())
        total = sum(len(x) * n for x, n in blocks.items())
        if repeated >= _REPEATED_CHARS and repeated / total >= _REPEATED_SHARE:
            bloated.append((repeated, repeated / total, s))
    if large:
        tokens, measured, s = max(large, key=lambda x: x[0])
        yield Hit(
            "medium",
            f"{len(large)} model requests exceeded {limit} input tokens",
            f"The largest had {'' if measured else 'an estimated '}{tokens} input tokens. Long inputs cost more, and "
            "models tend to miss details in them.",
            [f"{x.name}: {n} tokens{'' if m else ' (estimated)'}" for n, m, x in large[:5]],
            [x[2] for x in large],
            "medium" if measured else "low",
        )
    if bloated:
        chars, share, s = max(bloated, key=lambda x: x[0])
        yield Hit(
            "low",
            f"{len(bloated)} model requests contained the same text more than once",
            f"In the worst case, {share:.0%} of the long text blocks ({chars} characters) repeated an earlier block of "
            "the same request.",
            [f"{x.name}: {n} repeated characters" for n, _, x in bloated[:5]],
            [x[2] for x in bloated],
            "high",
        )


_VERSION_FIELDS = frozenset(
    {"version", "revision", "rev", "updated_at", "last_modified", "modified_at", "as_of", "sequence"}
)
_ISO_TIME = re.compile(r"\d{4}-\d\d-\d\d")


@detector(
    remediation="Use the most recent result: replace old values in the context, or read again just before acting.",
    limitations="Finds only values that contain digits, such as amounts, ids and dates, and only when the trace shows "
    "both the old and the new value. Using an old value on purpose, for example to undo a change, looks the same.",
)
def stale_context(ctx: Context) -> Iterator[Hit]:
    """The agent acted on a value after a later read had shown that it changed."""
    for s in ctx.bundle.of_kind(SpanKind.RETRIEVAL, SpanKind.MEMORY_READ, SpanKind.TOOL):
        expires = s.attributes.get("expires_at")
        if isinstance(expires, int | float) and s.status is Status.OK and expires < s.started_at:
            yield Hit(
                "medium", f"{s.name} returned data that had expired",
                f"The call declares that its data expired {s.started_at - expires:.0f} s before it was read.",
                [f"expires_at={expires}, read at {s.started_at:.0f}"], [s], "high",
            )  # fmt: skip
    changes: list[tuple[Span, Span, str, Any, Any]] = []
    for group in ctx.requests.values():
        if group[0].kind is SpanKind.LLM or group[0].side_effect:
            continue
        ok = [s for s in group if s.status is Status.OK]
        for old, new in zip(ok, ok[1:], strict=False):
            if ctx.result_keys[old.span_id] == ctx.result_keys[new.span_id]:
                continue
            before, after = dict(_flatten(old.output)), dict(_flatten(new.output))
            for path in before.keys() & after.keys():
                was, now = before[path], after[path]
                if was == now:
                    continue
                if path.rpartition(".")[2] in _VERSION_FIELDS and _older(now, was):
                    yield Hit(
                        "high", f"{new.name} returned an older version than before",
                        f"For the same request, {path} went backwards from {was} to {now}. A cache or replica probably "
                        "served old data.",
                        [f"{path}: {was} -> {now}"], [old, new], "high",
                    )  # fmt: skip
                changes.append((old, new, path, was, now))
    if changes:
        yield from _old_values_used(ctx, changes)


def _old_values_used(ctx: Context, changes: list[tuple[Span, Span, str, Any, Any]]) -> Iterator[Hit]:
    used: dict[Any, list[Span]] = defaultdict(list)
    for s in ctx.bundle.of_kind(SpanKind.TOOL):
        for v in set(_scalars(s.input)):
            used[v].append(s)
    produced: dict[Any, list[int]] = defaultdict(list)
    for s in ctx.operations:
        if s.kind is not SpanKind.LLM:  # a model repeating the value is the failure itself
            for v in set(_scalars(s.output)):
                produced[v].append(s.start_seq)
    given = set(_scalars(ctx.bundle.trace.input))
    reported = set()
    for old, new, path, was, now in changes:
        if not _distinctive(was) or was in given or was in set(_scalars(new.output)):
            continue
        for s in used.get(was, ()):
            if s.start_seq < (new.end_seq or new.start_seq) or s.span_id in reported:
                continue
            seen_again = produced[was]
            if bisect_right(seen_again, s.start_seq) > bisect_right(seen_again, new.start_seq):
                continue  # another source confirmed the old value in the meantime
            if now in set(_scalars(s.input)):
                continue  # the call mentions both, for example to describe the change
            reported.add(s.span_id)
            yield Hit(
                "high" if s.side_effect else "medium", f"{s.name} used an outdated value of {path}",
                f"{new.name} had already shown that {path} changed from {was} to {now}, but {s.name} was called with "
                f"{was}.",
                [f"first read: {path}={was}", f"later read: {path}={now}", _show(s)], [old, new, s], "medium",
            )  # fmt: skip


def _flatten(value: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _flatten(v, f"{path}.{k}" if path else k)
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _flatten(v, f"{path}.{i}" if path else str(i))
    else:
        yield path or "result", value


def _scalars(value: Any) -> Iterator[Any]:
    return (x for x in leaves(value) if x is not None and not isinstance(x, bool))


def _distinctive(v: Any) -> bool:
    """Unlikely to appear in an unrelated call by coincidence."""
    if isinstance(v, str):
        return len(v) >= 4 and any(c.isdigit() for c in v)
    return isinstance(v, int | float) and not isinstance(v, bool) and len(str(abs(v)).strip("0.")) >= 3


def _older(a: Any, b: Any) -> bool:
    if isinstance(a, str) and isinstance(b, str):
        return bool(_ISO_TIME.match(a) and _ISO_TIME.match(b)) and len(a) == len(b) and a < b
    numbers = all(isinstance(x, int | float) and not isinstance(x, bool) for x in (a, b))
    return numbers and a < b


# -- calls that failed ------------------------------------------------------------------------

_ARGUMENT_WORDS = re.compile(
    r"argument|parameter|missing|required|invalid|expected|must|should be|valid ", re.I
)


@detector(
    remediation="Show the model the tool's schema and the validation message, and let it correct the call.",
    limitations="Any TypeError or ValueError raised by a tool counts as an argument error, so a bug inside the tool can "
    "look like one. A call that the agent corrected in its next attempt is not reported.",
)
def invalid_tool_arguments(ctx: Context) -> Iterator[Hit]:
    """A tool rejected its arguments, or they violate the schema recorded with the call."""
    for name, spans in _by_name(ctx.bundle.tools).items():
        validators: dict[str, Draft202012Validator] = {}
        bad: list[tuple[Span, str, bool]] = []
        for i, s in enumerate(spans):
            corrected = i + 1 < len(spans) and spans[i + 1].status is Status.OK
            schema = s.attributes.get("input_schema")
            if isinstance(schema, dict) and not is_opaque(s.input):
                validator = validators.setdefault(
                    fingerprint(schema), Draft202012Validator(schema, registry=EMPTY_REGISTRY)
                )
                error = next(iter(validator.iter_errors(s.input)), None)
                if error is not None and not (corrected and s.status is Status.ERROR):
                    bad.append((s, f"{error.json_path}: {error.message}", True))
                    continue
            if _category(s) is ErrorCategory.INVALID_ARGUMENTS and not corrected:
                assert s.error is not None
                explicit = s.error.type != "ValueError" and bool(_ARGUMENT_WORDS.search(s.error.message))
                bad.append((s, _error(s), explicit))
        if bad:
            certain = any(explicit for *_, explicit in bad)
            worded = any(_ARGUMENT_WORDS.search(text) for _, text, _ in bad)
            yield Hit(
                "medium" if certain or worded else "low", f"{name} was called with invalid arguments",
                f"{len(bad)} of {len(spans)} calls to {name} had arguments that were rejected or do not fit its schema, "
                "and the next call did not correct them.",
                [f"{_show(s)}: {text}" for s, text, _ in bad[:5]], [s for s, *_ in bad],
                "high" if certain else "medium" if worded else "low",
            )  # fmt: skip


@detector(
    remediation="Raise the timeout if the tool is simply slow, retry idempotent calls, and handle the timeout explicitly.",
    limitations="A timeout that a later identical call recovered from is not reported. A tool that swallows its own "
    "timeout and returns normally cannot be recognised.",
)
def tool_timeout(ctx: Context) -> Iterator[Hit]:
    """A tool call timed out and the same request never succeeded afterwards."""
    timed_out = [
        s for s in ctx.operations
        if s.kind is not SpanKind.LLM and _category(s) is ErrorCategory.TIMEOUT and not ctx.recovered(s)
    ]  # fmt: skip
    for name, spans in _by_name(timed_out).items():
        unsafe = any(s.side_effect for s in spans)
        yield Hit(
            "high" if unsafe else _impact(ctx.bundle),
            f"{name} timed out",
            f"{len(spans)} calls to {name} timed out and were not completed by a later attempt."
            + (" It has side effects, so it is unknown whether they were applied." if unsafe else ""),
            [f"{_show(s)}: {_error(s)}" for s in spans[:5]],
            spans,
            "high",
        )


@detector(
    remediation="Retry with backoff, honour the provider's rate-limit headers, and configure a fallback model or service.",
    limitations="Failures that a later attempt or a fallback model recovered from are not reported. Classification uses "
    "the exception type and status code only.",
)
def provider_failure(ctx: Context) -> Iterator[Hit]:
    """A model provider or external service failed and nothing made up for it."""
    outage = {ErrorCategory.PROVIDER, ErrorCategory.RATE_LIMIT}
    model_errors = outage | {ErrorCategory.TIMEOUT, ErrorCategory.PERMISSION}
    answered = {_prompt_key(s): s.start_seq for s in ctx.bundle.llms if s.status is Status.OK}
    lost = []
    for s in ctx.operations:
        if s.kind is SpanKind.LLM:
            if _category(s) in model_errors and answered.get(_prompt_key(s), -1) < s.start_seq:
                lost.append(s)
        elif _category(s) in outage and not ctx.recovered(s):
            lost.append(s)
    for name, spans in _by_name(lost).items():
        kinds = Counter(str(_category(s)) for s in spans)
        yield Hit(
            _impact(ctx.bundle),
            f"{name} failed because of its provider ({', '.join(kinds)})",
            f"{len(spans)} requests failed for a reason outside the agent, and no later attempt or fallback answered them.",
            [_error(s) for s in spans[:5]],
            spans,
            "high",
        )


def _prompt_key(s: Span) -> str:
    """The request without the model name, to recognise fallbacks and escalations."""
    if is_opaque(s.input) or not isinstance(s.input, dict):
        return call_key(s) if not is_opaque(s.input) else s.span_id
    return fingerprint({k: v for k, v in s.input.items() if k != "model"})


@detector(
    remediation="Handle this error where it is raised, or validate its cause earlier.",
    limitations="The deepest recorded span is where the error became visible. Its cause may lie earlier, or in code that "
    "is not recorded.",
)
def unhandled_exception(ctx: Context) -> Iterator[Hit]:
    """An exception ended the run."""
    b = ctx.bundle
    if b.trace.status is not Status.ERROR:
        return
    chain = failure_chain(b)
    detail = b.trace.outcome.detail or (_error(chain[-1]) if chain else "no details recorded")
    cancelled = detail.startswith(("CancelledError", "KeyboardInterrupt"))
    where = f" It came from {chain[-1].name}." if chain else " It was raised outside every recorded step."
    yield Hit(
        "low" if cancelled else "high",
        "The run was cancelled"
        if cancelled
        else f"The run ended with an unhandled {detail.partition(':')[0]}",
        f"{detail}.{where}",
        [_error(s) for s in chain] or [detail],
        chain[::-1],
        "high",
    )


_LIMIT_ERROR = re.compile(
    r"budget|max_?turns|max_?iterations|graphrecursion|usagelimit|(?<!rate)limitexceeded|contextlength|tokenlimit|quota",
    re.IGNORECASE,
)


@detector(
    remediation="Find what consumed the budget (see repeated or oversized calls), or raise the limit deliberately.",
    limitations="Limits are known only from detector configuration, a 'budgets' entry in the trace metadata, or the "
    "name of a raised error.",
)
def budget_exhaustion(ctx: Context) -> Iterator[Hit]:
    """The run hit a configured budget or a step limit."""
    b = ctx.bundle
    for s in b.spans:
        if s.error and _LIMIT_ERROR.search(s.error.type):
            yield Hit("high", f"A limit stopped {s.name}", f"{_error(s)}.", [_error(s)], [s], "high")
            break
    else:
        kind = (b.trace.outcome.detail or "").partition(":")[0]
        if b.trace.status is Status.ERROR and _LIMIT_ERROR.search(kind):
            detail = str(b.trace.outcome.detail)
            yield Hit("high", "A limit stopped the run", f"{detail}.", [detail], [], "high")
    recorded = b.trace.metadata.get("budgets")
    budgets = {**(recorded if isinstance(recorded, dict) else {}), **ctx.config.budgets}
    measured = {
        "max_tokens": b.totals.total_tokens, "max_cost_usd": b.totals.cost_usd,
        "max_tool_calls": b.totals.tool_calls, "max_latency_ms": b.trace.duration_ms,
    }  # fmt: skip
    for name, limit in budgets.items():
        value = measured.get(name)
        if value is None or not isinstance(limit, int | float):
            continue
        if value > limit or (value == limit and _impact(b) == "high"):
            what = name.removeprefix("max_")
            yield Hit(
                "high" if _impact(b) == "high" else "medium", f"The {what} budget was used up",
                f"The run used {value:g} {what} of {limit:g}.", [f"{name}={limit:g}, measured {value:g}"], [], "high",
            )  # fmt: skip


# -- order and state -----------------------------------------------------------------------------


@detector(
    remediation="Enforce the prerequisite in code: refuse the call until the required step has succeeded.",
    limitations="Checks only prerequisites declared in the configuration or in a tool's 'requires' attribute. A step "
    "done outside recorded tools looks missing.",
)
def missing_prerequisite(ctx: Context) -> Iterator[Hit]:
    """A tool ran before a step that it requires had succeeded."""
    needs: dict[str, tuple[str, list[str], dict[str, Span]]] = {}

    def add(requirement: Any, spans: Iterable[Span]) -> None:
        spec = requirement if isinstance(requirement, dict) else {"tool": requirement}
        first, same_args = str(spec["tool"]), list(spec.get("same_args") or [])
        entry = needs.setdefault(dumps([first, same_args]), (first, same_args, {}))
        entry[2].update({s.span_id: s for s in spans})

    for tool, requirements in ctx.config.prerequisites.items():
        for r in requirements:
            add(r, calls(ctx.bundle, tool))
    for s in ctx.bundle.tools:
        declared = s.attributes.get("requires")
        for r in [declared] if isinstance(declared, str | dict) else declared or []:
            add(r, [s])
    for first, same_args, targets in needs.values():
        violations, _ = unmet_prerequisites(ctx.bundle, first, targets.values(), same_args)
        for name, spans in _by_name(violations).items():
            done = [s for s in spans if s.status is Status.OK]
            match = f" for the same {', '.join(same_args)}" if same_args else ""
            yield Hit(
                "critical" if any(s.side_effect for s in done) else "high" if done else "medium",
                f"{name} ran without {first}",
                f"{name} requires a successful {first}{match} first, but none had finished when it started.",
                [_show(s) for s in spans[:5]],
                spans,
                "low" if absence_unproven(ctx.bundle) else "high",
            )


@detector(
    remediation="Guard the state change in code, so that only allowed transitions can be written.",
    limitations="Needs configured transitions, and sees only states recorded with record_state. Changes between two "
    "snapshots are invisible.",
)
def incorrect_state_transition(ctx: Context) -> Iterator[Hit]:
    """A recorded state changed in a way the configuration does not allow."""
    snapshots = _by_name(ctx.bundle.of_kind(SpanKind.STATE))
    for name, spec in ctx.config.transitions.items():
        allowed = spec.get("allowed", spec)
        path = str(spec.get("path", "")) if "allowed" in spec else ""
        seen = [(s, get_path(s.output, path)) for s in snapshots.get(name, [])]
        seen = [(s, v) for s, v in seen if v is not MISSING]
        for (a, old), (b, new) in zip(seen, seen[1:], strict=False):
            if old != new and str(new) not in map(str, allowed.get(str(old), [])):
                yield Hit(
                    "high", f"State {name} changed from {old} to {new}",
                    f"From {old!r} only {allowed.get(str(old), [])} is allowed.",
                    [f"{path or name}: {old} -> {new}"], [a, b], "high",
                )  # fmt: skip


# -- finishing --------------------------------------------------------------------------------------

_CUT_OFF = frozenset({"length", "max_tokens", "max_output_tokens", "model_length", "MAX_TOKENS"})
_PENDING = frozenset({"pending", "todo", "to_do", "not_started", "in_progress", "open", "queued", "blocked"})
_PLAN_KEYS = ("todos", "todo", "tasks", "steps", "plan")


@detector(
    remediation="Await every call, and check that the plan is complete and the last response was not cut off before ending.",
    limitations="Sees unfinished calls, a truncated final response, and unfinished items in a recorded plan. It cannot "
    "tell whether the task itself was finished. A lost end event looks like an unfinished call.",
)
def premature_completion(ctx: Context) -> Iterator[Hit]:
    """The run ended normally although recorded work was unfinished."""
    b = ctx.bundle
    if b.trace.status is not Status.OK:
        return
    unfinished = [s for s in ctx.operations if s.status in (Status.RUNNING, Status.INTERRUPTED)]
    if unfinished and not b.trace.dropped_events:
        yield Hit(
            "high" if any(s.side_effect for s in unfinished) else "medium",
            f"The run ended while {len(unfinished)} calls were still running",
            "These calls started but had not returned when the run ended, so their results were not used.",
            [_show(s) for s in unfinished[:5]],
            unfinished,
            "medium",
        )
    if ctx.operations and ctx.operations[-1].kind is SpanKind.LLM:
        last = ctx.operations[-1]
        if (reason := finish_reason(last.output)) in _CUT_OFF:
            yield Hit(
                "medium", "The final model response was cut off",
                f"The provider stopped the last response because of its length limit ({reason}), and the run ended with "
                "it.",
                [f"{last.name}: finish reason {reason}"], [last], "high",
            )  # fmt: skip
    for name, spans in _by_name(b.of_kind(SpanKind.STATE)).items():
        items = _plan_items(spans[-1].output)
        open_items = [x for x in items if _is_open(x)]
        if open_items:
            yield Hit(
                "medium", f"The run ended with {len(open_items)} of {len(items)} planned steps unfinished",
                f"The last recorded state {name!r} still lists unfinished steps.",
                [_short(x) for x in open_items[:5]], [spans[-1]], "medium",
            )  # fmt: skip


def _plan_items(state: Any) -> list[dict[str, Any]]:
    if isinstance(state, dict):
        state = next((state[k] for k in _PLAN_KEYS if isinstance(state.get(k), list)), None)
    else:
        return []
    return [x for x in state or [] if isinstance(x, dict)]


def _is_open(item: dict[str, Any]) -> bool:
    status = item.get("status")
    return item.get("done") is False or item.get("completed") is False or (
        isinstance(status, str) and status.casefold().replace(" ", "_").replace("-", "_") in _PENDING
    )  # fmt: skip


#: Actions that text generation alone cannot perform. "I have updated the draft"
#: can be true without any tool call; "I have refunded the order" cannot.
_EXTERNAL = frozenset(
    {"refund", "cancel", "book", "transfer", "schedul", "send", "pay", "purchas", "submit", "deploy", "publish",
     "charg", "delet"}
)  # fmt: skip


@detector(
    remediation="Build the final message from tool results, and report an action as done only after its call succeeded.",
    limitations="Recognises common English phrases for a fixed list of actions, and links them to tools by name. An "
    "action done by code that is not recorded looks unsupported.",
)
def unsupported_completion_claim(ctx: Context) -> Iterator[Hit]:
    """The final answer says something was done, but no recorded call did it."""
    b = ctx.bundle
    if absence_unproven(b):
        return
    actions = [s for s in ctx.operations if s.kind is not SpanKind.LLM]
    seen: set[str] = set()
    for stem, sentence, first_person in claims(prose(b.trace.output)[:20_000]):
        if stem in seen:
            continue
        named = [s for s in actions if mentions(s.name, stem)]
        if any(_accomplished(s) and mentions([s.name, s.input], stem) for s in actions):
            continue
        if named:
            explanation = f"{', '.join(sorted({s.name for s in named}))} was called but never succeeded."
        elif first_person and stem in _EXTERNAL and b.tools:
            explanation = "No recorded call performs this action."
        else:
            continue
        seen.add(stem)
        yield Hit(
            "high", "The answer claims an action that did not happen", f"The final answer says so, but: {explanation}",
            [f"claim: {_short(sentence)}", *(_error(s) for s in named[:3])], named, "high" if named else "medium",
        )  # fmt: skip
    if seen or b.trace.outcome.status is not OutcomeStatus.SUCCESS or b.trace.outcome.source != "asserted":
        return
    effects = [s for s in actions if s.side_effect]
    failures = [s for s in effects if s.status is Status.ERROR]
    if failures and failures[-1] is effects[-1]:
        yield Hit(
            "medium", "The run was marked successful although its last side effect failed",
            f"{failures[-1].name} failed, and no later side effect succeeded.", [_error(failures[-1])],
            [failures[-1]], "medium",
        )  # fmt: skip


def _accomplished(s: Span) -> bool:
    """Returned normally and did not report failure in its result."""
    out = s.output
    refused = isinstance(out, dict) and (
        out.get("success") is False or out.get("ok") is False or bool(out.get("error"))
    )
    return s.status is Status.OK and not refused


_HEDGES = re.compile(
    r"\b(?:no|not|none|nothing|unable|cannot|unknown|unsure|sorry)\b|n['’]t\b", re.IGNORECASE
)


@detector(
    remediation="Answer only from retrieved material, and reject citations that are not among the retrieved sources.",
    limitations="Checks structured citation fields (citations, sources, references) and runs in which every search was "
    "empty. It does not judge whether a cited source supports the statement.",
)
def missing_evidence(ctx: Context) -> Iterator[Hit]:
    """The answer cites sources that were never retrieved, or answers from empty searches."""
    b = ctx.bundle
    out = b.trace.output
    observed = [s for s in ctx.operations if s.kind is not SpanKind.LLM and s.status is Status.OK]
    cited = _citations(out)
    if cited and not absence_unproven(b) and not any(is_opaque(s.output) for s in observed):
        haystack = "\n".join([dumps(b.trace.input), *(dumps([s.input, s.output]) for s in observed)])
        invented = [c for c in cited if dumps(c)[1:-1] not in haystack]
        if invented:
            yield Hit(
                "high", f"{len(invented)} of {len(cited)} cited sources were never retrieved",
                "The answer refers to sources that appear in no recorded tool result or input.",
                [f"cited but not seen: {_short(c)}" for c in invented[:5]], b.of_kind(SpanKind.RETRIEVAL), "high",
            )  # fmt: skip
    searches = b.of_kind(SpanKind.RETRIEVAL)
    text = prose(out)
    if (
        searches
        and all(s.status is not Status.OK or _empty(s.output) for s in searches)
        and not any(s.kind is not SpanKind.RETRIEVAL and informative(s) for s in observed)
        and len(words(text)) >= 3
        and not _HEDGES.search(text)
    ):
        yield Hit(
            "medium", "The agent answered although every search came back empty",
            "No search returned anything and no other tool supplied data, but the answer does not say so.",
            [*(_show(s) for s in searches[:3]), f"answer: {_short(text)}"], searches, "low",
        )  # fmt: skip


def _citations(output: Any) -> list[str]:
    if not isinstance(output, dict):
        return []
    found = []
    for key in ("citations", "sources", "references"):
        for item in output[key] if isinstance(output.get(key), list) else []:
            if isinstance(item, dict):
                item = next(
                    (item[k] for k in ("id", "doc_id", "source", "url", "title") if item.get(k)), None
                )
            if isinstance(item, str) and item:
                found.append(item)
    return found[:200]


def _empty(output: Any) -> bool:
    if isinstance(output, dict):
        lists = [v for v in output.values() if isinstance(v, list)]
        return not output or (bool(lists) and not any(lists))
    return output is None or output == [] or output == ""


# -- model use ------------------------------------------------------------------------------------------


@detector(
    remediation="Use the provider's structured-output mode, validate the response, and retry with the validation error.",
    limitations="Checks only requests whose response_format or output_schema attribute asks for JSON. An invalid response "
    "followed by a valid one from the same step is not reported.",
)
def invalid_structured_output(ctx: Context) -> Iterator[Hit]:
    """A model response was not the JSON that the request asked for."""
    for name, spans in _by_name(ctx.bundle.llms).items():
        bad: list[tuple[Span, str]] = []
        for s in spans:
            if _category(s) is ErrorCategory.PARSE:
                bad.append((s, _error(s)))
                continue
            wanted, schema = requested_format(s)
            text = response_text(s.output)
            if not wanted or s.status is not Status.OK or is_opaque(s.output):
                continue
            if text is None and not (s.attributes.get("output_schema") and isinstance(s.output, dict | list)):
                continue  # a tool call or a refusal, not a structured answer
            problem = _structure_problem(s.output if text is None else text, schema)
            if problem:
                bad.append((s, problem))
            else:
                bad.clear()
        if bad:
            yield Hit(
                "high" if _impact(ctx.bundle) == "high" else "medium", f"{name} returned invalid structured output",
                f"{len(bad)} responses did not have the requested structure, and no valid response followed.",
                [f"{problem}: {_short(response_text(s.output) or s.output)}" for s, problem in bad[:3]],
                [s for s, _ in bad], "high",
            )  # fmt: skip


def _structure_problem(value: Any, schema: dict[str, Any] | None) -> str | None:
    if isinstance(value, str):
        try:
            value = decode(value)
        except ValueError as exc:
            return f"not valid JSON ({exc})"
    if schema is None or is_opaque(schema):
        return None
    error = next(iter(Draft202012Validator(schema, registry=EMPTY_REGISTRY).iter_errors(value)), None)
    return f"{error.json_path}: {error.message}" if error else None


_ANSWER = Normalizer().extended(["usage", "model"])


@detector(
    remediation="Accept the cheaper model's answer when it passes your checks, and escalate only when it does not.",
    limitations="Compares answers word by word, so equivalent but differently worded answers are not reported. Needs "
    "model_tiers, a 'tier' attribute, or recorded costs to know which model is more expensive.",
)
def unnecessary_model_escalation(ctx: Context) -> Iterator[Hit]:
    """A more expensive model repeated a request and gave the same answer."""
    tiers = {m: i for i, m in enumerate(ctx.config.model_tiers)}

    def rank(s: Span) -> tuple[str, float] | None:
        model = s.model.model if s.model else None
        if model in tiers:
            return "tier", tiers[model]
        tier = s.attributes.get("tier")
        if isinstance(tier, int | float):
            return "tier", float(tier)
        return ("cost", s.cost.usd) if s.cost and s.cost.usd is not None else None

    groups: dict[str, list[Span]] = defaultdict(list)
    for s in ctx.bundle.llms:
        if s.status is Status.OK:
            groups[_prompt_key(s)].append(s)
    for group in groups.values():
        for a, b in zip(group, group[1:], strict=False):
            models = [s.model.model if s.model else None for s in (a, b)]
            low, high = rank(a), rank(b)
            if models[0] == models[1] or not low or not high or low[0] != high[0] or high[1] <= low[1]:
                continue
            if _answer(a) == _answer(b):
                yield Hit(
                    "low", f"Escalation from {models[0]} to {models[1]} did not change the answer",
                    "The more expensive model received the same request and gave the same answer.",
                    [f"{models[0]}: {_short(_answer(a))}", f"{models[1]}: {_short(_answer(b))}"], [a, b], "medium",
                )  # fmt: skip


def _answer(s: Span) -> str:
    text = response_text(s.output)
    return " ".join(words(text)) if text else dumps(_ANSWER(s.output))
