"""Terminal rendering. Trace content is untrusted: it is always passed through
``safe`` so that it cannot emit markup or terminal escape sequences."""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Sequence
from typing import Any

from rich.console import Console, Group
from rich.padding import Padding
from rich.table import Table
from rich.text import Text
from rich.tree import Tree

from ..core.models import EvaluationResult, Finding, Span, SpanKind, Status, TraceBundle
from ..core.reports import AlignedRow, DivergenceReport, Operation, ReplayRun
from ..regression import RegressionTestReport
from ..reporting.text import amount
from ..storage.store import TraceRow

console = Console(highlight=False, markup=False)
err_console = Console(stderr=True, highlight=False, markup=False)

ACCENT = "bold red"
DIM = "bright_black"
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_SEVERITY = {"critical": "bold red", "high": "red", "medium": "yellow", "low": "cyan", "info": DIM}


def safe(v: Any, limit: int = 120) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    s = _CONTROL.sub("\ufffd", s.replace("\n", " ").replace("\t", " "))
    return s if len(s) <= limit else s[: limit - 1] + "\u2026"


def when(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def mark(ok: bool | None) -> Text:
    return (
        Text("? unknown", style=DIM)
        if ok is None
        else Text("\u2713 success", style="green")
        if ok
        else Text("\u2717 failure", style="red")
    )


def _outcome(status: str) -> Text:
    return mark({"success": True, "failure": False}.get(status))


def traces_table(rows: Sequence[TraceRow]) -> Table:
    t = Table(box=None, header_style=DIM, pad_edge=False)
    for name, kw in (
        ("trace", {}),
        ("name", {}),
        ("outcome", {}),
        ("status", {}),
        ("steps", {"justify": "right"}),
        ("tokens", {"justify": "right"}),
        ("time", {"justify": "right"}),
        ("started", {}),
    ):
        t.add_column(name, no_wrap=True, **kw)  # type: ignore[arg-type]
    for r in rows:
        title = Text(safe(r.name, 32))
        if r.label:
            title.append(f"  {safe(r.label, 20)}", style="cyan")
        style = {"error": "red", "interrupted": "yellow", "running": "cyan"}.get(r.status.value, "")
        tokens = (
            None
            if r.input_tokens is None and r.output_tokens is None
            else (r.input_tokens or 0) + (r.output_tokens or 0)
        )
        t.add_row(
            r.trace_id[:12], title, _outcome(r.outcome.value), Text(r.status.value, style=style), str(r.span_count),
            f"{tokens:,}" if tokens is not None else "-", f"{r.duration_ms:,.0f} ms" if r.duration_ms is not None else "-",
            Text(when(r.started_at), style=DIM),
        )  # fmt: skip
    return t


def span_tree(b: TraceBundle, *, full: bool = False) -> Tree:
    t = b.trace
    head = Text(safe(t.name), style="bold")
    head.append(f"  {t.trace_id[:12]}", style=DIM)
    root = Tree(head, guide_style=DIM)
    nodes: dict[str | None, Tree] = {None: root}
    for s in b.spans:
        parent = nodes.get(s.parent_id if s.parent_id in b.by_id else None, root)
        nodes[s.span_id] = parent.add(_span_line(s, full))
    return root


def _span_line(s: Span, full: bool) -> Text:
    line = Text()
    glyph, style = {
        Status.OK: ("\u2713", "green"),
        Status.ERROR: ("\u2717", "red"),
        Status.RUNNING: ("\u2026", "cyan"),
        Status.INTERRUPTED: ("!", "yellow"),
    }[s.status]
    line.append(f"{glyph} ", style=style)
    line.append(f"{s.kind.value} ", style=DIM)
    line.append(safe(s.name, 60), style="bold" if s.kind in (SpanKind.AGENT, SpanKind.TASK) else "")
    if s.side_effect:
        line.append(" side effect", style="magenta")
    if s.attempt > 1:
        line.append(f" attempt {s.attempt}", style="yellow")
    if s.duration_ms is not None:
        line.append(f"  {s.duration_ms:.1f} ms", style=DIM)
    if s.usage and s.usage.total is not None:
        line.append(f"  {s.usage.total:,} tokens", style=DIM)
    limit = 2000 if full else 100
    if s.is_boundary or full:
        if s.input not in (None, {}):
            line.append(f"\n  in  {safe(s.input, limit)}", style=DIM)
        if s.output is not None:
            line.append(f"\n  out {safe(s.output, limit)}", style=DIM)
    if s.error:
        line.append(f"\n  {s.error.type}: {safe(s.error.message, limit)}", style="red")
    return line


def comparison(r: DivergenceReport, *, all_rows: bool = False) -> Group:
    first = r.get(r.first_meaningful)
    parts: list[Any] = []
    title = Text()
    title.append(
        f"{r.verdict.upper()}  ",
        style={"diverged": ACCENT, "inconclusive": "bold yellow"}.get(r.verdict, "bold green"),
    )
    title.append(safe(r.summary, 400))
    parts += [title, Text()]

    t = Table(box=None, pad_edge=False, header_style=DIM, expand=False)
    t.add_column("", justify="right", style=DIM, no_wrap=True)
    t.add_column("baseline", no_wrap=True, max_width=44)
    t.add_column("", no_wrap=True)
    t.add_column("candidate", no_wrap=True, max_width=44)
    t.add_column("", max_width=46)
    quiet = 0

    def flush() -> None:
        nonlocal quiet
        if quiet:
            t.add_row(
                "",
                Text(f"{quiet} identical step{'s' * (quiet != 1)}", style=DIM),
                Text("\u2502", style=DIM),
                "",
                "",
            )
            quiet = 0

    for row in r.rows:
        is_first = bool(first and first.id in row.divergence_ids and row.row == first.row)
        if row.relation == "same" and not all_rows and len(r.rows) > 14:
            quiet += 1
            continue
        flush()
        spine = (
            Text("\u2573", style=ACCENT) if is_first else Text("\u2502", style="red" if row.affected else DIM)
        )
        note = (
            Text("\u25c0 first meaningful divergence", style=ACCENT)
            if is_first
            else Text("affected", style="red")
            if row.affected
            else Text("" if row.relation == "same" else row.relation, style=DIM)
        )
        t.add_row(
            str(row.row), _op(row.baseline, row, is_first), spine, _op(row.candidate, row, is_first), note
        )
    flush()
    parts += [t, Text()]

    if first:
        parts.append(Text(f"First meaningful divergence  {safe(first.title, 200)}", style="bold"))
        parts.append(Text(f"  category    {first.category.value.replace('_', ' ')}"))
        parts.append(Text(f"  confidence  {r.confidence}"))
        if r.origin:
            parts.append(Text(f"  basis       {r.origin.basis}. {safe(r.origin.statement, 300)}"))
        for d in first.diffs[:5]:
            line = Text(f"  {safe(d.path, 40)}: ")
            line.append(safe(d.baseline, 60) if d.op != "added" else "(absent)", style="green")
            line.append(" \u2192 ")
            line.append(safe(d.candidate, 60) if d.op != "removed" else "(absent)", style="red")
            parts.append(line)
        parts += [
            Text(),
            Text("Evidence", style="bold"),
            *(Text(f"  \u2022 {safe(e.text, 300)}") for e in first.evidence),
        ]
        for i in r.interventions:
            verdict = {
                True: ("supports this step as the cause", "green"),
                False: ("this step alone does not explain it", "yellow"),
                None: ("inconclusive", DIM),
            }[i.supports_cause]
            parts += [
                Text(),
                Text("Controlled re-execution", style="bold"),
                Text(f"  {safe(i.description, 300)}"),
                Text(f"  before  {safe(i.outcome_before, 200)}"),
                Text(f"  after   {safe(i.outcome_after, 200)}"),
                Text(f"  result  {verdict[0]}", style=verdict[1]),
            ]
            if i.detail:
                parts.append(Text(f"  {safe(i.detail, 300)}", style=DIM))
        if r.alternatives:
            parts += [
                Text(),
                Text("Other explanations", style="bold"),
                *(Text(f"  \u2022 {safe(a, 300)}", style=DIM) for a in r.alternatives),
            ]
        if r.remediation:
            parts += [Text(), Text("Suggested fix", style="bold"), Text(f"  {safe(r.remediation, 400)}")]
        parts.append(Text())

    s = Table(box=None, pad_edge=False, header_style=DIM)
    for c in ("", "baseline", "candidate"):
        s.add_column(c)
    s.add_row(
        "outcome", _outcome(r.baseline.outcome.status.value), _outcome(r.candidate.outcome.status.value)
    )
    if r.baseline.outcome.detail or r.candidate.outcome.detail:
        s.add_row("", safe(r.baseline.outcome.detail or "", 60), safe(r.candidate.outcome.detail or "", 60))
    s.add_row("tokens", amount(r.baseline.tokens), amount(r.candidate.tokens))
    s.add_row("cost", amount(r.baseline.cost_usd, "$"), amount(r.candidate.cost_usd, "$"))
    parts.append(s)
    parts += [Text(f"! {safe(w, 300)}", style="yellow") for w in r.warnings]
    return Group(*parts)


def _op(op: Operation | None, row: AlignedRow, first: bool) -> Text:
    if op is None:
        return (
            Text("(not executed)", style=ACCENT if first else DIM)
            if row.relation != "moved"
            else Text(f"(see row {row.moved_to})", style=DIM)
        )
    style = "bold" if first else DIM if row.relation == "same" else ""
    text = Text(safe(op.name, 30), style=style)
    if op.status is Status.ERROR:
        text.append(" \u2717", style="red")
    if op.attempt > 1:
        text.append(f" x{op.attempt}", style="yellow")
    args = op.input if isinstance(op.input, dict) and op.kind is not SpanKind.LLM else None
    if args:
        text.append("  " + safe(", ".join(f"{v}" for v in args.values()), 28), style=DIM)
    return text


def findings(items: Sequence[Finding]) -> Group:
    parts: list[Any] = []
    for f in items:
        head = Text(f"{f.severity.upper():<9}", style=_SEVERITY[f.severity])
        head.append(safe(f.title, 200), style="bold")
        head.append(f"  {f.detector}, {f.confidence} confidence", style=DIM)
        body = [
            Text(safe(f.explanation, 600)),
            *(Text(f"\u2022 {safe(e, 300)}", style=DIM) for e in f.evidence[:6]),
        ]
        if f.remediation:
            body.append(Text(f"Fix: {safe(f.remediation, 400)}"))
        if f.limitations:
            body.append(Text(f"Limits: {safe(f.limitations, 400)}", style=DIM))
        parts += [head, Padding(Group(*body), (0, 0, 1, 9))]
    return Group(*parts) if parts else Group(Text("No detector fired.", style=DIM))


def evaluation(e: EvaluationResult) -> Table:
    t = Table(box=None, pad_edge=False, show_header=False)
    look = {
        "pass": ("\u2713", "green"),
        "fail": ("\u2717", "red"),
        "unknown": ("?", "yellow"),
        "error": ("!", "red"),
    }
    for r in e.results:
        glyph, style = look[r.status]
        t.add_row(Text(glyph, style=style), safe(r.rule, 50), Text(safe(r.message, 200), style=DIM))
    return t


def replay_run(r: ReplayRun) -> Group:
    ok = {"comparable": "green", "degraded": "yellow", "incomparable": "red"}[r.comparability]
    head = Text(f"{r.mode.value} replay {r.status}", style="bold")
    head.append(f"  {r.comparability}", style=ok)
    head.append(f"  guarantee: {r.guarantee.replace('_', ' ')}", style=DIM)
    counts: dict[str, int] = {}
    for m in r.matches:
        counts[m.how] = counts.get(m.how, 0) + 1
    labels = {
        "exact": "answered from the recording",
        "canonical": "answered after normalization",
        "override": "overridden",
        "live": "run for real",
        "unmatched": "without a recorded answer",
        "blocked": "blocked",
    }
    lines = [Text(f"  {n} call{'s' * (n != 1)} {labels[k]}") for k, n in counts.items()]
    return Group(
        head,
        *lines,
        *(Text(f"  ! {safe(x, 400)}", style="yellow") for x in r.reasons),
        *([Text(f"  {safe(r.error, 400)}", style="red")] if r.error else []),
    )


def tests(reports: Sequence[RegressionTestReport]) -> Group:
    look = {
        "passed": ("PASS", "green"),
        "failed": ("FAIL", "bold red"),
        "invalid": ("UNDECIDED", "yellow"),
        "error": ("ERROR", "red"),
    }
    parts: list[Any] = []
    for r in reports:
        word, style = look[r.status]
        line = Text(f"{word:<10}", style=style)
        line.append(r.name, style="bold")
        line.append(f"  {r.duration_ms:.0f} ms", style=DIM)
        parts += [line, Padding(Text(safe(r.message, 500), style=DIM), (0, 0, 0, 10))]
    ok = sum(r.passed for r in reports)
    parts += [Text(), Text(f"{ok} of {len(reports)} passed", style="green" if ok == len(reports) else "red")]
    return Group(*parts)
