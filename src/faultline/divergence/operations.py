"""Layers 1 and 3a: from spans to comparable operations.

An execution becomes a list of operations in *canonical* order: siblings that
overlapped in time are ordered by content instead of by who started first, so
two runs of the same parallel code produce the same list.
"""

from __future__ import annotations

import heapq
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from ..core.canonical import Normalizer, dumps, sha256
from ..core.models import CONTAINER_KINDS, Span, SpanKind, Status, TraceBundle
from ..core.reports import Operation

_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_@.:/-]{2,}[A-Za-z0-9]")
_OP_TEXT_LIMIT = 64_000
_TOTAL_TEXT_BUDGET = 32_000_000


@dataclass(slots=True)
class Op:
    i: int
    span: Span
    """The deciding attempt: the last one of a retry chain."""
    key: str
    """Fingerprint of kind, name and normalized input."""
    result: str
    """Fingerprint of status and normalized output."""
    scope: tuple[str, ...]
    attempts: list[Span]
    group: int | None = None
    _shape: set[str] | None = None

    @property
    def shape(self) -> set[str]:
        """Tokens that identify the step among calls of the same name."""
        if self._shape is None:
            # A model request grows with the conversation, so use its answer.
            s = self.span
            self._shape = _tokens(s.output if s.kind is SpanKind.LLM else s.input, 8000)
        return self._shape

    @property
    def kind(self) -> SpanKind:
        return self.span.kind

    @property
    def name(self) -> str:
        return self.span.name

    @property
    def failed(self) -> bool:
        return self.span.status in (Status.ERROR, Status.INTERRUPTED)

    @property
    def is_effect(self) -> bool:
        return self.span.side_effect or self.kind is SpanKind.MEMORY_WRITE

    @property
    def is_read(self) -> bool:
        return self.kind in (SpanKind.TOOL, SpanKind.RETRIEVAL, SpanKind.MEMORY_READ) and not self.is_effect

    def view(self) -> Operation:
        s = self.span
        return Operation(
            index=self.i, span_id=s.span_id, kind=s.kind, name=s.name, scope=list(self.scope), status=s.status,
            attempt=len(self.attempts), side_effect=self.is_effect, parallel_group=self.group, input=s.input,
            output=s.output, error=s.error, model=s.model.model if s.model else None,
            tokens=s.usage.total if s.usage else None, cost_usd=s.cost.usd if s.cost else None,
            duration_ms=s.duration_ms,
        )  # fmt: skip


@dataclass
class Execution:
    bundle: TraceBundle
    ops: list[Op]
    deps: list[set[int]] = field(default_factory=list)
    """deps[j]: indices of operations that j's input was built from."""
    introduced: list[set[str]] = field(default_factory=list)
    """introduced[i]: tokens that first appeared in the output of i."""
    final_deps: set[int] = field(default_factory=set)
    """Operations the final output was built from."""

    def reach(self, start: Iterable[int]) -> set[int]:
        """Operations that depend, directly or not, on any of ``start``."""
        users: list[list[int]] = [[] for _ in self.ops]
        for j, ds in enumerate(self.deps):
            for d in ds:
                users[d].append(j)
        seen = set(start)
        stack = list(seen)
        while stack:
            for j in users[stack.pop()]:
                if j not in seen:
                    seen.add(j)
                    stack.append(j)
        return seen


def extract(bundle: TraceBundle, norm: Normalizer) -> Execution:
    order = _canonical_order(bundle, norm)
    ops: list[Op] = []
    last_in_scope: dict[tuple[str, ...], Op] = {}
    for s, group in order:
        scope = tuple(
            a.name for a in reversed(bundle.ancestors(s)) if a.kind in (SpanKind.AGENT, SpanKind.TASK)
        )
        key = _key(s, norm)
        prev = last_in_scope.get(scope)
        if prev is not None and prev.key == key and prev.failed:
            # Same call again after a failure: one operation, several attempts.
            prev.attempts.append(s)
            prev.span = s
            prev.result = _result(s, norm)
            continue
        op = Op(len(ops), s, key, _result(s, norm), scope, [s], group)
        ops.append(op)
        last_in_scope[scope] = op
    ex = Execution(bundle, ops)
    _infer_dependencies(ex)
    return ex


def _key(s: Span, norm: Normalizer) -> str:
    return sha256(f"{s.kind.value}\0{s.name}\0{dumps(norm(s.input))}")


def _result(s: Span, norm: Normalizer) -> str:
    err = f"{s.error.type}\0{s.error.message}" if s.error else ""
    return sha256(f"{s.status.value}\0{dumps(norm(s.output))}\0{err}")


def _canonical_order(bundle: TraceBundle, norm: Normalizer) -> list[tuple[Span, int | None]]:
    children = bundle.children
    out: list[tuple[Span, int | None]] = []
    groups = 0
    # Explicit stack: recursion would overflow on deeply nested traces.
    stack: list[tuple[Span | None, int | None]] = [(None, None)]
    while stack:
        node, group = stack.pop()
        kids = children.get(node.span_id if node else None, [])
        if node is not None and (node.kind not in CONTAINER_KINDS or not kids):
            if not node.name.startswith("artifact:"):
                out.append((node, group))
        expanded: list[tuple[Span, int | None]] = []
        for cluster in _overlapping(kids):
            if len(cluster) == 1:
                expanded.append((cluster[0], group))
            else:
                groups += 1
                expanded.extend((s, groups) for s in _order_parallel(cluster, norm))
        stack.extend(reversed(expanded))
    return out


def _overlapping(spans: Sequence[Span]) -> list[list[Span]]:
    clusters: list[list[Span]] = []
    end = -1.0
    for s in spans:  # already sorted by start_seq
        if clusters and s.start_seq < end:
            clusters[-1].append(s)
        else:
            clusters.append([s])
            end = -1.0
        end = max(end, float("inf") if s.end_seq is None else float(s.end_seq))
    return clusters


def _order_parallel(cluster: list[Span], norm: Normalizer) -> list[Span]:
    """Topological order over real dependencies, ties broken by content."""
    n = len(cluster)
    keys = [(s.kind.value, s.name, _key(s, norm), s.start_seq) for s in cluster]
    index = {s.span_id: i for i, s in enumerate(cluster)}
    waits = [0] * n
    users: list[list[int]] = [[] for _ in range(n)]
    produced = [_tokens(s.output) for s in cluster] if n <= 200 else [set()] * n
    consumed = [_tokens(s.input) for s in cluster] if n <= 200 else [set()] * n
    for j, s in enumerate(cluster):
        before = {index[d] for d in s.depends_on if d in index}
        for i, p in enumerate(cluster):
            finished_first = p.end_seq is not None and p.end_seq < s.start_seq
            if finished_first and (produced[i] - consumed[i]) & consumed[j]:
                before.add(i)
        for i in before - {j}:
            waits[j] += 1
            users[i].append(j)
    ready = [(keys[i], i) for i in range(n) if waits[i] == 0]
    heapq.heapify(ready)
    out: list[Span] = []
    while ready:
        _, i = heapq.heappop(ready)
        out.append(cluster[i])
        for j in users[i]:
            waits[j] -= 1
            if waits[j] == 0:
                heapq.heappush(ready, (keys[j], j))
    if len(out) < n:  # cyclic declared dependencies
        done = {s.span_id for s in out}
        out.extend(s for s in cluster if s.span_id not in done)
    return out


def text_of(v: Any, limit: int = _OP_TEXT_LIMIT) -> str:
    if v is None:
        return ""
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    # Keep the tail: in a growing message list the newest context is last.
    return s if len(s) <= limit else s[: limit // 4] + s[-(limit - limit // 4) :]


def _tokens(v: Any, limit: int = _OP_TEXT_LIMIT) -> set[str]:
    return set(_TOKEN.findall(text_of(v, limit)))


tokens_of = _tokens


def _infer_dependencies(ex: Execution) -> None:
    """Data flow by token provenance.

    A token (identifier, amount, word) belongs to the first operation whose
    output contained it, unless it was already known from the task input or an
    earlier request. If it later shows up in another operation's input, that
    operation depends on its owner. Declared dependencies are added as given.
    This is inference from values: it can miss derived values and cannot see
    decisions made in unrecorded code.
    """
    known = _tokens(ex.bundle.trace.input)
    owner: dict[str, int] = {}
    by_span = {s.span_id: op.i for op in ex.ops for s in op.attempts}
    last_llm: dict[tuple[str, ...], int] = {}
    writers: dict[str, int] = {}
    handed_to: dict[str, int] = {}
    spent = 0
    for op in ex.ops:
        limit = _OP_TEXT_LIMIT if spent < _TOTAL_TEXT_BUDGET else 4_000
        inp, out = _tokens(op.span.input, limit), _tokens(op.span.output, limit)
        spent += min(limit, 12 * (len(inp) + len(out)))
        deps = {owner[t] for t in inp if t in owner}
        for d in op.span.depends_on:
            if d in by_span:
                deps.add(by_span[d])
        if op.kind is not SpanKind.LLM and op.scope in last_llm:
            deps.add(last_llm[op.scope])  # the model chose this step
        for agent in op.scope:
            if agent in handed_to:
                deps.add(handed_to[agent])  # it works on what it was handed
        if op.kind is SpanKind.HANDOFF and (target := op.span.attributes.get("to")):
            handed_to[str(target)] = op.i
        if op.kind is SpanKind.MEMORY_READ and op.name in writers:
            deps.add(writers[op.name])
        if op.kind is SpanKind.MEMORY_WRITE:
            writers[op.name] = op.i
        if op.kind is SpanKind.LLM:
            last_llm[op.scope] = op.i
        deps.discard(op.i)
        ex.deps.append({d for d in deps if d < op.i})
        known.update(t for t in inp if t not in owner)
        fresh = {t for t in out if t not in known and t not in owner}
        for t in fresh:
            owner[t] = op.i
        ex.introduced.append(fresh)
    ex.final_deps = {owner[t] for t in _tokens(ex.bundle.trace.output) if t in owner}
    if ex.ops and (last := max(last_llm.values(), default=None)) is not None:
        ex.final_deps.add(last)
