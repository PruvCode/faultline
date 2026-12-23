"""Plain Markdown and JUnit renderings of results."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any
from xml.etree import ElementTree as ET  # noqa: S405 - only used to write

from ..core.reports import DivergenceReport, SideTotals

if TYPE_CHECKING:
    from ..regression import RegressionTestReport


def amount(v: float | int | None, unit: str = "") -> str:
    """Missing values are named as such; they are never shown as zero."""
    if v is None:
        return "not reported"
    if unit == "$":
        return f"${v:.4f}" if v < 1 else f"${v:.2f}"
    return f"{v:,.0f}{unit}" if v >= 10 or isinstance(v, int) else f"{v:.2f}{unit}"


def _cell(v: Any) -> str:
    # Trace content is untrusted: keep it from forming tables, links or HTML.
    s = str(v).replace("\n", " ")
    for ch in "\\`*_[]<>|#!":
        s = s.replace(ch, "\\" + ch)
    return s.replace("@", "@\u200b")


def comparison_markdown(r: DivergenceReport, *, max_rows: int = 60) -> str:
    out = [f"## {_cell(r.task)}: {r.verdict}", "", _cell(r.summary), ""]
    first = r.get(r.first_meaningful)
    if first:
        out += [
            f"**Category:** {first.category.value.replace('_', ' ')}  ",
            f"**Confidence:** {r.confidence}  ",
        ]
        if r.origin:
            out += [f"**Basis:** {r.origin.basis}. {_cell(r.origin.statement)}", ""]
        out += ["**Evidence**", "", *(f"- {_cell(e.text)}" for e in first.evidence), ""]
        for i in r.interventions:
            result = {
                True: "supports this step as the cause",
                False: "does not support this step as the sole cause",
                None: "inconclusive",
            }[i.supports_cause]
            out += [
                "**Controlled re-execution**",
                "",
                f"- {_cell(i.description)}",
                f"- Before: {_cell(i.outcome_before)}. After: {_cell(i.outcome_after)}.",
                f"- Result: {result}. {_cell(i.detail or '')}",
                "",
            ]
        if r.alternatives:
            out += ["**Other explanations**", "", *(f"- {_cell(a)}" for a in r.alternatives), ""]
        if r.remediation:
            out += [f"**Suggested fix:** {_cell(r.remediation)}", ""]
    out += ["| | Baseline | Candidate |", "|---|---|---|"]
    rows: list[tuple[str, Any]] = [
        ("Outcome", lambda s: _cell(s.outcome.status.value + (f": {s.outcome.detail}" if s.outcome.detail else ""))),
        ("Operations", lambda s: s.operations), ("Tokens", lambda s: amount(s.tokens)),
        ("Cost (estimated or billed)", lambda s: amount(s.cost_usd, "$")), ("Duration", lambda s: amount(s.duration_ms, " ms")),
    ]  # fmt: skip
    sides: tuple[SideTotals, SideTotals] = (r.baseline, r.candidate)
    out += [f"| {name} | {get(sides[0])} | {get(sides[1])} |" for name, get in rows]
    out += ["", "| # | Baseline | Candidate | |", "|---|---|---|---|"]
    for row in r.rows[:max_rows]:
        mark = (
            "**first meaningful divergence**"
            if first and first.id in row.divergence_ids and row.row == first.row
            else "affected"
            if row.affected
            else ""
            if row.relation == "same"
            else row.relation
        )
        out.append(
            f"| {row.row} | {_cell(row.baseline.name) if row.baseline else '-'} | {_cell(row.candidate.name) if row.candidate else '-'} | {mark} |"
        )
    if len(r.rows) > max_rows:
        out.append(f"\n{len(r.rows) - max_rows} more rows not shown.")
    out += [f"\n> {_cell(w)}" for w in r.warnings]
    return "\n".join(out) + "\n"


def tests_markdown(reports: Sequence[RegressionTestReport]) -> str:
    ok = sum(r.passed for r in reports)
    out = [
        f"## FAULTLINE: {ok} of {len(reports)} regression tests passed",
        "",
        "| Test | Result | Detail |",
        "|---|---|---|",
    ]
    out += [f"| {_cell(r.name)} | {r.status} | {_cell(r.message)} |" for r in reports]
    for r in reports:
        if not r.passed and r.divergence and r.divergence.first_meaningful:
            out += ["", comparison_markdown(r.divergence)]
    return "\n".join(out) + "\n"


def junit_xml(reports: Sequence[RegressionTestReport]) -> str:
    suite = ET.Element("testsuite", name="faultline", tests=str(len(reports)),
                       failures=str(sum(r.status == "failed" for r in reports)),
                       errors=str(sum(r.status in ("error", "invalid") for r in reports)))  # fmt: skip
    for r in reports:
        case = ET.SubElement(
            suite, "testcase", classname="faultline", name=r.name, time=f"{r.duration_ms / 1e3:.3f}"
        )
        if not r.passed:
            ET.SubElement(
                case, "failure" if r.status == "failed" else "error", message=_xml(r.message), type=r.status
            )
    return ET.tostring(suite, encoding="unicode", xml_declaration=True)


def _xml(s: str) -> str:
    return "".join(c for c in s if c in "\t\n\r" or 0x20 <= ord(c) <= 0xD7FF or 0xE000 <= ord(c) <= 0xFFFD)
