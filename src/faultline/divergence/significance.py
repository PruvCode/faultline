"""Deciding which differences matter.

Each difference collects *signals*, each a named, weighted reason with evidence.
The weights are ordinal judgements, not fitted probabilities: a broken rule beats
a changed effect, which beats data flow, which beats mere position in time.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from ..core.canonical import dumps
from ..core.models import Confidence, EvaluationResult, OutcomeStatus, RuleResult, SpanKind, Status
from ..core.reports import DivergenceCategory as Cat
from ..core.reports import Evidence, FieldDiff, Significance
from .operations import Execution, Op, tokens_of
from .structural import Differ, IdMap, compare_text

if TYPE_CHECKING:
    from .engine import CompareOptions, Row

RULE = 5.0
EFFECT = 3.0
VALUE_FLOW = 3.0
GUARD = 2.5
NEW_FAILURE = 2.5
LOOP = 2.5
DEPENDENCY = 1.5
DECISION = 1.0
ORIGIN = 1.0
MEANINGFUL = 2.5
UNCERTAIN = 1.0

#: Words that mark a step as a precondition for what follows it.
GUARD_WORDS = frozenset(
    "verify verification check validate validation confirm confirmation authorize authorise authenticate approve "
    "approval ensure eligibility permission permissions consent policy review audit test tests lint backup lock "
    "preview screen assert guard compliance".split()
)
_NAME_PART = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")


@dataclass
class Difference:
    category: Cat
    title: str
    explanation: str
    b: Op | None = None
    c: Op | None = None
    rows: list[int] = field(default_factory=list)
    diffs: list[FieldDiff] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)
    signals: dict[str, float] = field(default_factory=dict)
    terminal: bool = False
    """Changes the result itself: an effect, recorded state or the output."""
    decision: tuple[str, str] | None = None
    healed: bool = False
    """The difference demonstrably went no further."""
    significance: Significance = "benign"
    confidence: Confidence = "low"
    _weights: dict[int, float] = field(default_factory=dict)

    @property
    def score(self) -> float:
        return sum(self.signals.values())

    @property
    def position(self) -> float:
        if self.category is Cat.INPUT:
            return -1
        return self.rows[0] if self.rows else float("inf")

    def signal(self, name: str, weight: float, kind: str, text: str, *ops: Op | None) -> None:
        self.signals[name] = weight
        e = Evidence(kind=kind, text=text, span_ids=[o.span.span_id for o in ops if o])  # type: ignore[arg-type]
        self.evidence.append(e)
        self._weights[id(e)] = weight

    def strongest_first(self) -> list[Evidence]:
        return sorted(
            self.evidence, key=lambda e: -self._weights.get(id(e), RULE if e.kind == "rule" else 0.0)
        )


@dataclass
class Assessment:
    differences: list[Difference]
    ranked: list[Difference]
    first: Difference | None
    verdict: Literal["identical", "equivalent", "diverged", "inconclusive"]
    outcome_changed: bool | None
    affected: set[int]
    basis: Literal["temporal", "dependency", "rule"]
    origin_statement: str
    alternatives: list[str]
    confidence: Confidence
    confidence_reasons: list[str]
    remediation: str | None


def assess(
    left: Execution, right: Execution, rows: list[Row], trace_input: list[FieldDiff], output: list[FieldDiff],
    verdicts: tuple[EvaluationResult, EvaluationResult] | None, opts: CompareOptions,
) -> Assessment:  # fmt: skip
    ctx = _Context(left, right, rows, output, opts)
    diffs = ctx.collect(trace_input)
    ctx.score(diffs)
    if verdicts:
        _apply_rules(diffs, verdicts, left, right)
    asserted_ok = all(
        e.bundle.trace.outcome.source == "asserted" and e.bundle.trace.outcome.status is OutcomeStatus.SUCCESS
        for e in (left, right)
    )
    for d in diffs:
        d.significance, d.confidence = _classify(d, ctx.outcome_changed, asserted_ok)
    diffs.sort(key=lambda d: d.position)
    meaningful = [d for d in diffs if d.significance == "meaningful"]
    if not meaningful and ctx.outcome_changed:
        # Something went wrong and nothing explains it well: offer the best lead.
        leads = [d for d in diffs if d.signals and not d.healed] or [d for d in diffs if not d.healed]
        if leads:
            best = max(leads, key=lambda d: (d.score, -d.position))
            best.significance, best.confidence = "meaningful", "low"
            meaningful = [best]
    first = meaningful[0] if meaningful else None
    ranked = sorted(
        diffs, key=lambda d: (d is not first, d.significance != "meaningful", -d.score, d.position)
    )
    if meaningful:
        verdict: Any = "diverged"
    elif any(d.significance == "uncertain" for d in diffs):
        verdict = "inconclusive"
    else:
        verdict = "equivalent" if diffs else "identical"
    affected = ctx.affected(first) if first else set()
    basis, statement = _origin(first)
    confidence, reasons = _confidence(first, ctx.outcome_changed)
    return Assessment(
        diffs, ranked, first, verdict, ctx.outcome_changed, affected, basis, statement,
        _alternatives(first, [d for d in ranked if not d.rows or not affected.issuperset(d.rows)], left, right), confidence, reasons, _remediation(first),
    )  # fmt: skip


def _classify(
    d: Difference, outcome_changed: bool | None, asserted_ok: bool
) -> tuple[Significance, Confidence]:
    conf: Confidence = "high" if "rule" in d.signals else "medium" if d.score >= MEANINGFUL else "low"
    if "rule" in d.signals:
        return "meaningful", conf
    if d.healed:
        return "benign", "medium"
    if asserted_ok:
        # The application checked both results. Changed effects still deserve a look.
        return ("uncertain" if d.terminal and d.category is not Cat.OUTCOME else "benign"), "medium"
    if outcome_changed is False:
        kept = {k for k in d.signals if k in ("guard", "loop", "order")}
        return ("meaningful" if kept else "benign"), "medium"
    if d.score >= MEANINGFUL:
        return "meaningful", conf
    return ("uncertain" if d.score >= UNCERTAIN else "benign"), conf


class _Context:
    def __init__(
        self,
        left: Execution,
        right: Execution,
        rows: list[Row],
        output: list[FieldDiff],
        opts: CompareOptions,
    ) -> None:
        self.left, self.right, self.rows, self.output, self.opts = left, right, rows, output, opts
        self.output_equivalent = self._texts_agree(output)
        self.outcome_changed: bool | None = None
        self.sums: set[int] = set()
        """Rows whose numbers changed by as much as the numbers in the final output."""

    # -- collecting ------------------------------------------------------------------

    def collect(self, trace_input: list[FieldDiff]) -> list[Difference]:
        out: list[Difference] = []
        if trace_input:
            d = Difference(Cat.INPUT, "the task input is different", _fields(trace_input), diffs=trace_input)
            d.rows = [-1]
            out.append(d)
        for r in self.rows:
            d2 = self._row(r)
            if d2 is not None:
                d2.rows = d2.rows or [r.n]
                out.append(d2)
        out = self._join_replacements(out)
        out = self._attach_decisions(out)
        self._result(out)
        self._cost(out)
        for d in out:
            d.rows = [n for n in d.rows if n >= 0] if d.category is not Cat.INPUT else []
        return out

    def _row(self, r: Row) -> Difference | None:
        b, c = r.b, r.c
        if r.moved_to is not None:
            return self._moved(r) if b is not None else None
        if b is None or c is None:
            return self._one_sided(r)
        if len(b.attempts) != len(c.attempts) and b.failed == c.failed and not r.inputs and not r.outputs:
            d = Difference(
                Cat.RETRY, f"{b.name} took {len(c.attempts)} attempt(s) instead of {len(b.attempts)}",
                "The number of attempts differs; the final result of the step is the same.", b, c,
            )  # fmt: skip
            d.healed = len(c.attempts) - len(b.attempts) < 5
            return d
        if b.failed != c.failed:
            worse = c if c.failed else b
            err = worse.span.error
            what = f"{err.type}: {err.message}" if err else worse.span.status.value
            side = (
                "failed in the candidate" if c.failed else "failed in the baseline but not in the candidate"
            )
            cat = Cat.RETRY if len(b.attempts) != len(c.attempts) and c.failed else _output_category(c)
            d = Difference(cat, f"{c.name} {side}", what, b, c, diffs=r.inputs)
            d.signal("failure", NEW_FAILURE, "diff", f"{c.name} {side} ({what})", b, c)
            d.terminal = c.is_effect
            return d
        if not r.inputs and not r.outputs:
            return None
        if c.kind is SpanKind.LLM:
            return self._model(r, b, c)
        if r.inputs:
            cat = {
                SpanKind.RETRIEVAL: Cat.RETRIEVAL,
                SpanKind.HANDOFF: Cat.CONTEXT,
                SpanKind.STATE: Cat.STATE,
            }.get(c.kind, Cat.TOOL_ARGUMENT)
            d = Difference(
                cat,
                f"{c.name} was called with different arguments ({_paths(r.inputs)})",
                _fields(r.inputs),
                b,
                c,
                diffs=r.inputs + r.outputs,
            )
            if not r.outputs and not c.is_effect and c.kind is not SpanKind.HANDOFF:
                d.healed = True
                d.evidence.append(
                    Evidence(
                        kind="diff",
                        text="The result was the same despite the different arguments.",
                        span_ids=[c.span.span_id],
                    )
                )
            elif c.is_effect and not self._texts_agree(r.inputs):
                d.terminal = True
            return d
        what = (
            "ended up different"
            if c.kind is SpanKind.STATE
            else "returned a different result for the same arguments"
        )
        d = Difference(
            _output_category(c),
            f"{c.name} {what}",
            _fields(r.outputs),
            b,
            c,
            diffs=r.outputs,
        )
        d.terminal = c.kind is SpanKind.STATE or (c.is_effect and not self._texts_agree(r.outputs))
        return d

    def _model(self, r: Row, b: Op, c: Op) -> Difference:
        outputs = [x for x in r.outputs if not _is_usage(x.path)]
        if not outputs:
            d = Difference(
                Cat.CONTEXT,
                f"{c.name} received a different request ({_paths(r.inputs)})",
                _fields(r.inputs),
                b,
                c,
                diffs=r.inputs,
            )
            d.healed = True  # same answer to a different question
            d.evidence.append(
                Evidence(kind="diff", text="The model's response was the same.", span_ids=[c.span.span_id])
            )
            return d
        d = Difference(
            Cat.MODEL_DECISION,
            f"{c.name} answered differently",
            _fields(outputs),
            b,
            c,
            diffs=outputs + r.inputs,
        )
        if self._texts_agree(outputs):
            d.healed = True
            d.evidence.append(
                Evidence(
                    kind="similarity",
                    text="The two responses state the same facts in different words (lexical comparison, not proof).",
                    span_ids=[c.span.span_id],
                )
            )
            return d
        if not r.inputs:
            d.evidence.append(
                Evidence(
                    kind="note",
                    text="Both sides sent the same request, so this is variation in the model or its provider.",
                    span_ids=[c.span.span_id],
                )
            )
        return d

    def _one_sided(self, r: Row) -> Difference:
        op = r.op
        if r.c is None:
            again = any(x.c is not None and x.c.kind is op.kind and x.c.name == op.name for x in self.rows)
            title = f"{op.name} was called fewer times" if again else f"{op.name} was not called"
            text = "The baseline performed this step; the candidate did not."
        else:
            again = any(x.b is not None and x.b.kind is op.kind and x.b.name == op.name for x in self.rows)
            title = (
                f"{op.name} was called an extra time"
                if again
                else f"{op.name} was called, which the baseline never did"
            )
            text = "The candidate performed a step that the baseline did not."
        cat = {
            SpanKind.LLM: Cat.MODEL_DECISION, SpanKind.HANDOFF: Cat.MODEL_DECISION, SpanKind.STATE: Cat.STATE,
            SpanKind.RETRIEVAL: Cat.RETRIEVAL, SpanKind.MEMORY_READ: Cat.CONTEXT, SpanKind.MEMORY_WRITE: Cat.STATE,
        }.get(op.kind, Cat.TOOL_SELECTION)  # fmt: skip
        d = Difference(cat, title, text, r.b, r.c)
        d.terminal = op.is_effect and not (r.c is not None and op.failed)
        if r.c is not None and op.failed:
            d.signal("failure", NEW_FAILURE, "diff", f"The extra call to {op.name} failed", op)
        return d

    def _moved(self, r: Row) -> Difference:
        twin = self.rows[r.moved_to]  # type: ignore[index]
        b, c = r.b, twin.c
        assert b is not None and c is not None
        d = Difference(
            Cat.TOOL_SELECTION,
            f"{b.name} ran at a different point",
            "The same call was made in both executions, in a different order.",
            b,
            c,
            diffs=r.outputs,
        )
        d.rows = [min(r.n, twin.n), max(r.n, twin.n)]
        crossed = self._crossed_effect(b, c)
        if crossed is not None and not c.is_effect:
            d.signal(
                "order", GUARD if b.i < crossed[0].i else UNCERTAIN, "diff",
                f"{b.name} ran before {crossed[0].name} in the baseline and after it in the candidate"
                if b.i < crossed[0].i else f"{b.name} ran after {crossed[0].name} in the baseline and before it in the candidate",
                b, c, crossed[1],
            )  # fmt: skip
        elif c.is_effect and (check := self._overtaken(b, c)) is not None:
            # Which of the two moved is up to the alignment; the check is what matters.
            before, after = check
            d.title, d.b, d.c = f"{before.name} ran at a different point", before, after
            d.signal(
                "order", GUARD, "diff",
                f"{before.name} ran before {b.name} in the baseline and after it in the candidate", before, after, c,
            )  # fmt: skip
        elif crossed is not None:
            d.signal(
                "effect order",
                UNCERTAIN,
                "diff",
                f"{b.name} and {crossed[0].name} were performed in the opposite order",
                b,
                c,
            )
        elif not r.outputs:
            d.healed = True
            d.evidence.append(
                Evidence(
                    kind="diff",
                    text="No operation it passed depends on it, and it returned the same result.",
                    span_ids=[c.span.span_id],
                )
            )
        return d

    def _overtaken(self, b: Op, c: Op) -> tuple[Op, Op] | None:
        """The first read that preceded this effect in the baseline and no longer does."""
        for r in self.rows:
            if r.b and r.c and r.b.is_read and r.b.i < b.i and r.c.i > c.i:
                if r.b.group is None or r.b.group != b.group:
                    return r.b, r.c
        return None

    def _crossed_effect(self, b: Op, c: Op) -> tuple[Op, Op] | None:
        for r in self.rows:
            eb = r.b
            ec = r.c if r.moved_to is None else self.rows[r.moved_to].c
            if eb is None or ec is None or eb is b or not eb.is_effect:
                continue
            together = (eb.group is not None and eb.group == b.group) or (
                ec.group is not None and ec.group == c.group
            )
            if (b.i < eb.i) != (c.i < ec.i) and not together:
                return eb, ec
        return None

    def _join_replacements(self, diffs: list[Difference]) -> list[Difference]:
        """X missing right next to an extra Y is one choice: Y instead of X."""
        out: list[Difference] = []
        for d in diffs:
            p = out[-1] if out else None
            if (
                p is not None and p.b and not p.c and d.c and not d.b and p.b.kind is d.c.kind
                and d.rows[0] - p.rows[-1] == 1 and p.b.scope == d.c.scope and p.b.name != d.c.name
            ):  # fmt: skip
                p.c, p.rows = d.c, p.rows + d.rows
                p.title = f"{d.c.name} was called instead of {p.b.name}"
                p.explanation = "The candidate chose a different operation at this point."
                p.terminal = p.terminal or d.terminal
                p.signals |= d.signals
                p.evidence += d.evidence
                if _same_payload(p.b, d.c):
                    p.healed = not p.terminal
                    p.evidence.append(
                        Evidence(
                            kind="diff",
                            text="Both operations returned the same data.",
                            span_ids=[p.b.span.span_id, d.c.span.span_id],
                        )
                    )
            else:
                out.append(d)
        return out

    def _attach_decisions(self, diffs: list[Difference]) -> list[Difference]:
        """Fold model responses into the steps they led to.

        "The model answered differently" and "a different tool ran" are one
        divergence seen twice. The step is reported and the pair of responses
        behind it becomes evidence, and the point where a replay can intervene.
        """
        absorbed: set[int] = set()
        by_row = {n: d for d in diffs for n in d.rows}
        for step in diffs:
            op = step.c or step.b
            if (
                op is None
                or step.healed
                or op.kind is SpanKind.LLM
                or step.category is Cat.RETRY
                or not step.rows
            ):
                continue
            asked_b = self._decision("b", step, op.scope)
            asked_c = self._decision("c", step, op.scope)
            if asked_b is None or asked_c is None:
                continue
            (row_b, llm_b), (row_c, llm_c) = asked_b, asked_c
            before, after = _requested(llm_b), _requested(llm_c)
            if before == after:
                continue
            step.decision = (llm_b.span.span_id, llm_c.span.span_id)
            step.signal(
                "decision",
                DECISION,
                "diff",
                f"{llm_c.name} asked for {_asks(after)} where the baseline asked for {_asks(before)}",
                llm_b,
                llm_c,
            )
            changed = Differ(self.opts.normalizer, IdMap()).diff(llm_b.span.input, llm_c.span.input)
            if changed:
                step.evidence.append(
                    Evidence(
                        kind="diff",
                        text=f"The model request also differed: {_paths(changed)}",
                        span_ids=[llm_c.span.span_id],
                    )
                )
            for n in (row_b, row_c):
                d = by_row.get(n)
                if d is not None and d is not step and (n < step.rows[0] or d.b is None or d.c is None):
                    absorbed.add(id(d))
        return [d for d in diffs if id(d) not in absorbed]

    def _decision(self, side: str, step: Difference, scope: tuple[str, ...]) -> tuple[int, Op] | None:
        """The model response that chose this step on one side or, where the step
        is missing, the response that chose something else at that point."""
        present = (step.b if side == "b" else step.c) is not None
        start = step.rows[0]
        order = range(start - 1, -1, -1) if present else range(start + 1, len(self.rows))
        for n in order:
            op = self.rows[n].b if side == "b" else self.rows[n].c
            if op is not None and op.kind is SpanKind.LLM and op.scope == scope:
                return n, op
        return None

    def _result(self, diffs: list[Difference]) -> None:
        """Compare outcomes using every signal the traces contain."""
        a, b = self.left.bundle.trace, self.right.bundle.trace
        sa, sb = a.outcome.status, b.outcome.status
        known = OutcomeStatus.UNKNOWN not in (sa, sb)
        notes = []
        if known and sa is not sb:
            notes.append(
                f"the outcome changed from {sa.value} to {sb.value}"
                + (f" ({b.outcome.detail})" if b.outcome.detail else "")
            )
        if (a.status is Status.ERROR) != (b.status is Status.ERROR):
            notes.append(
                f"the candidate run ended with status {b.status.value}, the baseline with {a.status.value}"
            )
        if self.output and not self.output_equivalent:
            notes.append("the final output is different")
        effects = any(d.terminal for d in diffs)
        has_output = a.output is not None and b.output is not None
        if known:
            self.outcome_changed = sa is not sb
        elif notes or effects:
            self.outcome_changed = True
        elif has_output or any(o.is_effect or o.kind is SpanKind.STATE for o in self.right.ops):
            self.outcome_changed = False
        if notes:
            text = "; ".join(notes)
            d = Difference(
                Cat.OUTCOME, notes[0], text[0].upper() + text[1:] + ".", diffs=self.output, terminal=True
            )
            d.rows = [len(self.rows)]
            d.signal("effect", EFFECT, "outcome", d.explanation)
            if not any(not x.healed for x in diffs):
                d.category = Cat.OUTCOME if self.output else Cat.UNKNOWN
                d.evidence.append(
                    Evidence(
                        kind="note",
                        text="Every recorded operation matched. The cause is in code or state that was not recorded.",
                    )
                )
            diffs.append(d)
        elif self.output:
            diffs.append(Difference(
                Cat.OUTCOME, "the final output is worded differently", _fields(self.output), diffs=self.output, healed=True,
                rows=[len(self.rows)], evidence=[Evidence(kind="similarity", text="Same facts in different words (lexical comparison, not proof).")],
            ))  # fmt: skip

    def _cost(self, diffs: list[Difference]) -> None:
        a, b = self.left.bundle.totals, self.right.bundle.totals
        for what, x, y in (("cost", a.cost_usd, b.cost_usd), ("token use", a.total_tokens, b.total_tokens)):
            if x and y and y / x >= self.opts.cost_ratio:
                d = Difference(
                    Cat.COST,
                    f"{what} rose {y / x:.1f}x",
                    f"{x:g} in the baseline, {y:g} in the candidate.",
                    rows=[len(self.rows) + 1],
                )
                d.signal("cost", UNCERTAIN, "diff", d.explanation)
                self._where_it_grew(d)
                diffs.append(d)
                return

    def _where_it_grew(self, d: Difference) -> None:
        """Point at the first model call that accounts for a real share of the increase."""
        grew = []
        for r in self.rows:
            x, y = (o.span.usage.total or 0 if o and o.span.usage else 0 for o in (r.b, r.c))
            if y > x and r.c is not None:
                grew.append((r, x, y))
        total = sum(y - x for _, x, y in grew)
        for r, x, y in grew:
            if y >= self.opts.cost_ratio * x and (y - x) >= total / (2 * len(grew)):
                d.b, d.c = r.b, r.c
                text = (
                    f"{r.op.name} is the first call that grew: {x:,} to {y:,} tokens"
                    if x
                    else (f"{r.op.name} is the first extra call that adds to it: {y:,} tokens")
                )
                d.evidence.append(
                    Evidence(kind="diff", text=text, span_ids=[r.c.span.span_id] if r.c else [])
                )
                return

    # -- scoring -------------------------------------------------------------------------

    def score(self, diffs: list[Difference]) -> None:
        terminals = [d for d in diffs if d.terminal]
        lost, gained = self._changed_tokens(terminals)
        flow = self._propagation()
        ends_b = {d.b.i for d in terminals if d.b} | (
            self.left.final_deps if self.output and not self.output_equivalent else set()
        )
        ends_c = {d.c.i for d in terminals if d.c} | (
            self.right.final_deps if self.output and not self.output_equivalent else set()
        )
        ends = {n for n, r in enumerate(self.rows) if (r.b and r.b.i in ends_b) or (r.c and r.c.i in ends_c)}
        ends |= self.sums
        for d in diffs:
            if d.terminal and "effect" not in d.signals:
                d.signal("effect", EFFECT, "outcome", f"This changes what the agent did: {d.title}", d.b, d.c)
            if d.category is Cat.INPUT:
                d.signal(
                    "effect",
                    EFFECT,
                    "diff",
                    "The two executions were given different tasks, so later differences may be expected.",
                )
            if d.healed or d.category in (Cat.INPUT, Cat.OUTCOME, Cat.COST):
                continue
            self._guard(d)
            self._loop(d)
            flows = self._flow(d, lost, gained)
            if flows and not d.terminal:
                shown = ", ".join(repr(t) for t in sorted(flows, key=lambda t: (-len(t), t))[:3])
                d.signal(
                    "value flow",
                    VALUE_FLOW,
                    "propagation",
                    f"Values from this step appear in the changed result: {shown}",
                    d.b,
                    d.c,
                )
            elif (
                not d.terminal
                and d.rows
                and (_reach(flow, d.rows) & (ends - set(d.rows)) or self.sums & set(d.rows))
            ):
                d.signal(
                    "dependency",
                    DEPENDENCY,
                    "propagation",
                    "The changed result depends on this step.",
                    d.b,
                    d.c,
                )

        self._origins(diffs, flow)

    def _propagation(self) -> dict[int, set[int]]:
        """Row -> later rows a change could have travelled to.

        A change only travels through steps that themselves differ, so equal rows
        end a path even when values from them are used later.
        """
        row_b = {r.b.i: r.n for r in self.rows if r.b}
        row_c = {r.c.i: r.n for r in self.rows if r.c}
        differs = {r.n for r in self.rows if r.differs}
        users: dict[int, set[int]] = {}
        earlier: dict[tuple[str, tuple[str, ...]], list[int]] = {}
        for r in self.rows:
            if r.n not in differs:
                continue
            sources = set()
            if r.b:
                sources |= {row_b[i] for i in self.left.deps[r.b.i]}
            if r.c:
                sources |= {row_c[i] for i in self.right.deps[r.c.i]}
            same_tool = earlier.setdefault((r.op.name, r.op.scope), [])
            if r.b and r.c and not r.inputs and r.outputs and r.op.kind is not SpanKind.LLM:
                # Equal arguments, another answer: an earlier call that was given something else left other state.
                sources |= set(same_tool)
            if r.b is None or r.c is None or r.inputs:
                same_tool.append(r.n)
            for n in sources & differs - {r.n}:
                users.setdefault(n, set()).add(r.n)
        self._arithmetic(users)
        return users

    def _arithmetic(self, users: dict[int, set[int]]) -> None:
        """Link numbers that changed by the same factor or the same amount.

        Code between two calls often multiplies or adds. The new value then
        shares no text with its source, but the change keeps its size.
        """
        earlier: list[tuple[int, list[tuple[float, float]]]] = []
        for r in [x for x in self.rows if x.b and x.c and x.differs and x.op.kind is not SpanKind.LLM][
            :_MAX_NUMERIC
        ]:
            got = _changed_numbers(r.inputs)
            for n, made in earlier:
                if got and n not in users.get(r.n, ()) and _same_change(made, got):
                    users.setdefault(n, set()).add(r.n)
            if made := _changed_numbers(r.outputs):
                earlier.append((r.n, made))
        final = _changed_numbers(self.output)
        self.sums = {n for n, made in earlier if final and _same_change(made, final)}

    def _origins(self, diffs: list[Difference], flow: dict[int, set[int]]) -> None:
        live = [d for d in diffs if not d.healed and d.rows and d.rows[0] < len(self.rows)]
        for d in live:
            if d.signals.keys().isdisjoint({"dependency", "value flow"}):
                continue
            if any(
                o is not d and o.position < d.position and _reach(flow, o.rows) & set(d.rows) for o in live
            ):
                continue
            d.signal(
                "origin",
                ORIGIN,
                "propagation",
                "No earlier recorded step explains this difference.",
                d.b,
                d.c,
            )

    def _guard(self, d: Difference) -> None:
        op = d.b
        if op is None or op.is_effect or op.kind in (SpanKind.LLM, SpanKind.STATE) or not _is_guard(op.name):
            return
        gone = d.c is None or d.c.name != op.name
        if not gone and d.category is not Cat.TOOL_ARGUMENT:
            return
        if d.c is not None and gone and _is_guard(d.c.name) and not d.c.failed:
            return  # replaced by another check
        start = max(d.rows)
        effect = next((r.c for r in self.rows[start + 1 :] if r.c and r.c.is_effect and not r.c.failed), None)
        if effect is not None:
            verb = "without it" if gone else "although it checked something else"
            d.signal(
                "guard",
                GUARD,
                "diff",
                f"{op.name} reads as a precondition, and {effect.name} still ran {verb}",
                op,
                effect,
            )

    def _loop(self, d: Difference) -> None:
        if d.b is not None or d.c is None or d.c.kind is SpanKind.LLM:
            return
        op = d.c
        same = [o for o in self.right.ops if o.key == op.key and o.result == op.result]
        extra = len(same) - sum(1 for o in self.left.ops if o.key == op.key)
        if extra >= 3:
            d.signal(
                "loop",
                LOOP,
                "diff",
                f"{op.name} was called {len(same)} times with the same arguments and the same result",
                *same[:5],
            )

    def _changed_tokens(self, terminals: list[Difference]) -> tuple[set[str], set[str]]:
        lost: set[str] = set()
        gained: set[str] = set()
        for d in terminals:
            if d.diffs:
                for x in d.diffs:
                    before, after = tokens_of(x.baseline), tokens_of(x.candidate)
                    lost |= before - after
                    gained |= after - before
            elif d.b and not d.c:
                lost |= tokens_of(d.b.span.input)
            elif d.c and not d.b:
                gained |= tokens_of(d.c.span.input)
        return lost, gained

    def _flow(self, d: Difference, lost: set[str], gained: set[str]) -> set[str]:
        """Values this step contributed that the result lost or gained."""
        before = self.left.introduced[d.b.i] if d.b else set()
        after = self.right.introduced[d.c.i] if d.c else set()
        if d.b and d.c:
            out_b, out_c = tokens_of(d.b.span.output), tokens_of(d.c.span.output)
            if not d.diffs or self._same_question(d):
                # It was asked the same thing, so whatever is new in the answer started here.
                before, after = out_b, out_c
            before, after = before - out_c, after - out_b
        return (before & lost) | (after & gained)

    def _same_question(self, d: Difference) -> bool:
        return len(d.rows) == 1 and d.rows[0] < len(self.rows) and not self.rows[d.rows[0]].inputs

    def affected(self, first: Difference) -> set[int]:
        start = max((n for n in first.rows if n < len(self.rows)), default=-1)
        reach_c = self.right.reach([first.c.i]) if first.c else set()
        reach_b = self.left.reach([first.b.i]) if first.b else set()
        out = set()
        for r in self.rows[start + 1 :]:
            differs = r.b is None or r.c is None or bool(r.inputs or r.outputs) or not r.same_status
            touched = (r.c is not None and r.c.i in reach_c) or (r.b is not None and r.b.i in reach_b)
            guarded = "guard" in first.signals and r.c is not None and r.c.is_effect
            if guarded or (differs and touched) or (differs and first.category is Cat.INPUT):
                out.add(r.n)
        return out

    def _texts_agree(self, diffs: list[FieldDiff]) -> bool:
        """Every difference is prose saying the same thing."""
        for x in diffs:
            if not (isinstance(x.baseline, str) and isinstance(x.candidate, str)):
                return False
            if (
                " " not in x.baseline.strip()
                or not compare_text(x.baseline, x.candidate, self.opts.semantic).likely_equivalent
            ):
                return False
        return True


# -- rules -------------------------------------------------------------------------------------


def _apply_rules(
    diffs: list[Difference],
    verdicts: tuple[EvaluationResult, EvaluationResult],
    left: Execution,
    right: Execution,
) -> None:
    for before, after in zip(verdicts[0].results, verdicts[1].results, strict=True):
        if after.status != "fail" or before.status == "fail":
            continue
        target = _rule_target(after, diffs)
        text = f"Rule {after.rule} passes on the baseline and fails on the candidate: {after.message}"
        if target is None:
            target = Difference(
                Cat.COST if "max_" in after.rule else Cat.UNKNOWN,
                f"rule {after.rule} is broken",
                after.message,
            )
            spans = [s for s in after.span_ids if s]
            target.c = next((o for o in right.ops if o.span.span_id in spans), None)
            diffs.append(target)
        target.signals["rule"] = RULE
        target.evidence.insert(0, Evidence(kind="rule", text=text, span_ids=after.span_ids))


def _rule_target(r: RuleResult, diffs: list[Difference]) -> Difference | None:
    if r.rule.startswith("max_"):
        cost = next((d for d in diffs if d.category is Cat.COST), None)
        if cost is not None:
            return cost
    words = set(re.findall(r"[\w.-]+", f"{r.rule} {r.message} {dumps(r.expected)}"))
    spans = set(r.span_ids)
    live = [d for d in diffs if d.category not in (Cat.OUTCOME, Cat.INPUT, Cat.COST)]
    moved = [
        d for d in live if d.b and d.c and len(d.rows) == 2 and d.b.name == d.c.name and d.b.name in words
    ]
    missing = [d for d in live if d.b and (d.c is None or d.c.name != d.b.name) and d.b.name in words]
    for group in (
        moved if r.rule in ("before", "tool_order") else [],
        missing,
        [d for d in live if d.c and any(s.span_id in spans for s in d.c.attempts)],
        [d for d in live if d.c and d.c.name in words],
    ):
        if group:
            return min(group, key=lambda d: d.position)
    if r.rule.startswith("output") or r.rule.startswith("outcome"):
        return (
            None
            if any(not d.healed for d in live)
            else next((d for d in diffs if d.category is Cat.OUTCOME), None)
        )
    return None


_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w.]*\d)")
_MAX_NUMERIC = 400


def _changed_numbers(diffs: list[FieldDiff]) -> list[tuple[float, float]]:
    out = []
    for d in diffs[:20]:
        a, b = d.baseline, d.candidate
        if isinstance(a, str) and isinstance(b, str):
            x, y = _NUMBER.findall(a[:2000]), _NUMBER.findall(b[:2000])
            if len(x) == len(y) and _NUMBER.sub("#", a[:2000]) == _NUMBER.sub("#", b[:2000]):
                out += [(float(p), float(q)) for p, q in zip(x, y, strict=True) if p != q]
        elif all(isinstance(v, int | float) and not isinstance(v, bool) for v in (a, b)):
            out.append((float(a), float(b)))
    return out


def _same_change(xs: list[tuple[float, float]], ys: list[tuple[float, float]]) -> bool:
    for a, b in xs:
        for c, d in ys:
            if abs(b - a) >= 2 and math.isclose(b - a, d - c, rel_tol=1e-9):
                return True
            if a and b and c and d and math.isclose(b / a, d / c, rel_tol=1e-9):
                return True
    return False


def _reach(users: dict[int, set[int]], start: list[int]) -> set[int]:
    seen, stack = set(start), list(start)
    while stack:
        for n in users.get(stack.pop(), ()):
            if n not in seen:
                seen.add(n)
                stack.append(n)
    return seen


# -- wording ------------------------------------------------------------------------------------


def _origin(first: Difference | None) -> tuple[Any, str]:
    if first is None:
        return "temporal", ""
    if "rule" in first.signals:
        return (
            "rule",
            "A rule that the baseline satisfies is broken at this step. No controlled re-execution has confirmed that it caused the final result.",
        )
    if first.signals.keys() & {"value flow", "dependency", "guard", "order", "effect"}:
        return (
            "dependency",
            "The changed result depends on this step. This is inferred from recorded values and order; it has not been tested by re-execution.",
        )
    return (
        "temporal",
        "This is the earliest difference that could matter. Coming first does not make it the cause.",
    )


def _confidence(first: Difference | None, outcome_changed: bool | None) -> tuple[Confidence, list[str]]:
    if first is None:
        return ("medium" if outcome_changed is False else "low"), []
    reasons = [f"{name} (+{w:g})" for name, w in sorted(first.signals.items(), key=lambda kv: -kv[1])]
    if first.confidence == "medium" and outcome_changed and len(first.signals) >= 2 and first.score >= 5:
        return "high", reasons
    if outcome_changed is None:
        reasons.append("Neither trace says whether the task succeeded.")
    return first.confidence, reasons or ["Only the order of events points here."]


def _alternatives(
    first: Difference | None, ranked: list[Difference], left: Execution, right: Execution
) -> list[str]:
    if first is None:
        return []
    out = [
        f"{d.title} ({d.significance})"
        for d in ranked
        if d is not first and d.signals and d.category is not Cat.OUTCOME
    ][:3]
    if (
        first.c is not None
        and first.b is not None
        and first.category in (Cat.TOOL_OUTPUT, Cat.RETRIEVAL, Cat.STATE)
        and not first.b.key != first.c.key
    ):
        out.append("The environment changed between the runs: the same call returned something else.")
    if any(o.kind is SpanKind.LLM for o in right.ops):
        out.append(
            "Model sampling: one run on each side cannot separate a systematic change from chance. Repeated trials can."
        )
    return out


def _remediation(first: Difference | None) -> str | None:
    if first is None:
        return None
    name = (first.b or first.c).name if (first.b or first.c) else ""  # type: ignore[union-attr]
    if "guard" in first.signals or ("rule" in first.signals and first.b and first.c is None):
        return f"Make {name} a required step in code rather than in the prompt, and add a `before` rule for it to the regression test."
    return {
        Cat.INPUT: "Compare runs of the same task, or treat this as an expected change.",
        Cat.CONTEXT: "Check how context is assembled before this step: what was dropped, reordered or stale.",
        Cat.RETRIEVAL: f"Check the query and the index behind {name}.",
        Cat.MODEL_DECISION: "Compare the two model requests for this step, then rerun it several times to see whether the change is systematic.",
        Cat.TOOL_SELECTION: f"Check why the model or the code stopped choosing the baseline's step, and add a `require_tool` or `tool_order` rule for {name}.",
        Cat.TOOL_ARGUMENT: f"Validate the arguments of {name} before calling it.",
        Cat.TOOL_OUTPUT: f"Check what changed behind {name}, or pin it with a fixture.",
        Cat.STATE: f"Check what last wrote the state read by {name}.",
        Cat.RETRY: f"Check the retry policy and the availability of {name}.",
        Cat.COST: "Set a token or cost budget rule and look for repeated work.",
    }.get(first.category)  # fmt: skip


def _output_category(op: Op) -> Cat:
    return {
        SpanKind.RETRIEVAL: Cat.RETRIEVAL, SpanKind.STATE: Cat.STATE, SpanKind.MEMORY_READ: Cat.STATE,
        SpanKind.MEMORY_WRITE: Cat.STATE, SpanKind.LLM: Cat.MODEL_DECISION, SpanKind.HANDOFF: Cat.CONTEXT,
    }.get(op.kind, Cat.TOOL_OUTPUT)  # fmt: skip


def _requested(op: Op) -> list[str]:
    """Tool calls a model response asks for, as canonical text."""
    found: list[str] = []

    def walk(v: Any, depth: int) -> None:
        if depth > 6:
            return
        if isinstance(v, list):
            for x in v:
                walk(x, depth + 1)
        elif isinstance(v, dict):
            inner = v.get("function")
            fn: dict[str, Any] = inner if isinstance(inner, dict) else v
            name = fn.get("name") or v.get("tool") or v.get("action")
            args = next((fn[k] for k in ("arguments", "args", "input", "parameters") if k in fn), None)
            if isinstance(name, str) and (args is not None or "tool" in v or "action" in v):
                found.append(f"{name}({dumps(args) if args is not None else ''})")
                return
            for k, x in v.items():
                if k != "usage":
                    walk(x, depth + 1)

    walk(op.span.output, 0)
    return found


def _asks(calls: list[str]) -> str:
    return ", ".join(c if len(c) <= 80 else c[:77] + "..." for c in calls[:3]) or "no tool"


def _same_payload(a: Op, b: Op) -> bool:
    return (
        not a.failed
        and not b.failed
        and a.span.output is not None
        and dumps(a.span.output) == dumps(b.span.output)
    )


def _is_guard(name: str) -> bool:
    return any(p.lower() in GUARD_WORDS for p in _NAME_PART.findall(name))


def _is_usage(path: str) -> bool:
    return path == "usage" or path.startswith("usage.")


def _paths(diffs: list[FieldDiff]) -> str:
    counts = Counter(re.sub(r"\.\d+(?=\.|$)", "[]", d.path) for d in diffs)
    names = list(counts)
    return ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")


def _fields(diffs: list[FieldDiff]) -> str:
    lines = []
    for d in diffs[:3]:
        if d.note:
            lines.append(f"{d.path}: {d.note}")
        elif d.op == "removed":
            lines.append(f"{d.path} {_short(d.baseline)} is missing")
        elif d.op == "added":
            lines.append(f"{d.path} {_short(d.candidate)} is new")
        else:
            lines.append(f"{d.path} changed from {_short(d.baseline)} to {_short(d.candidate)}")
    if len(diffs) > 3:
        lines.append(f"{len(diffs) - 3} more")
    return "; ".join(lines) + ("." if lines else "")


def _short(v: Any) -> str:
    s = dumps(v)
    return s if len(s) <= 90 else s[:87] + "..."
