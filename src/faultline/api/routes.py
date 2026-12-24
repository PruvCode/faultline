"""API routes. See docs/api.md for the contract."""

# No postponed annotations here: FastAPI must resolve the local `Scoped` alias.

import datetime as dt
import time
from collections import Counter, defaultdict
from typing import Annotated, Any, Literal

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import BaseModel, ConfigDict

from .. import __version__
from ..core.canonical import Normalizer
from ..core.config import FaultlineConfig, agents_of, load_agent
from ..core.errors import ConfigError, NotFoundError
from ..core.models import SpanKind, Status
from ..diagnostics import diagnose
from ..divergence import compare
from ..divergence.operations import extract
from ..evaluation import evaluate, load_rules, rule_catalog
from ..replay import MatchPolicy, replay
from ..sdk.runtime import runtime
from ..storage import schema as t
from ..storage.store import Store

MAX_GRAPH_NODES = 1500


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CompareBody(_Body):
    baseline: str
    candidate: str
    rules: list[Any] = []
    save: bool = True


class ReplayBody(_Body):
    trace: str
    mode: Literal["playback", "fixture", "counterfactual"]
    agent: str | None = None
    changes: dict[str, Any] = {}
    tool_overrides: dict[str, Any] = {}


class EvaluateBody(_Body):
    trace: str
    rules: list[Any]


class LabelBody(_Body):
    label: str | None = None


class PruneBody(_Body):
    older_than_days: float | None = None
    keep_last: int | None = None
    dry_run: bool = True


def build_router(cfg: FaultlineConfig, base: Store, server: dict[str, Any]) -> APIRouter:
    r = APIRouter()

    def scoped(x_faultline_project: Annotated[str | None, Header()] = None) -> Store:
        return base.scoped(x_faultline_project) if x_faultline_project else base

    Scoped = Annotated[Store, Depends(scoped)]

    @r.get("/health")
    def health(store: Scoped) -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "project": store.project,
            "home": str(store.home),
            "offline": cfg.offline,
        }

    @r.get("/projects")
    def projects(store: Scoped) -> list[str]:
        return store.projects() or [store.project]

    @r.get("/overview")
    def overview(store: Scoped, days: Annotated[int, Query(ge=1, le=365)] = 30) -> dict[str, Any]:
        return _overview(store, days)

    # -- traces

    @r.get("/traces")
    def traces(
        store: Scoped, limit: Annotated[int, Query(ge=1, le=500)] = 50, cursor: str | None = None, search: str | None = None,
        status: str | None = None, outcome: str | None = None, tool: str | None = None, model: str | None = None,
        experiment_id: str | None = None, since: float | None = None,
    ) -> Any:  # fmt: skip
        return store.list_traces(
            limit=limit,
            cursor=cursor,
            search=search,
            status=status,
            outcome=outcome,
            tool=tool,
            model=model,
            experiment_id=experiment_id,
            since=since,
        )

    @r.get("/facets")
    def facets(store: Scoped) -> dict[str, list[str]]:
        mine = sa.select(t.traces.c.trace_id).where(t.traces.c.project == store.project)
        with store.engine.connect() as c:

            def distinct(col: sa.Column[Any], tid: sa.Column[Any]) -> list[str]:
                q = sa.select(col).where(tid.in_(mine), col.is_not(None)).distinct().order_by(col).limit(500)
                return list(c.scalars(q))

            return {
                "tools": distinct(t.tool_calls.c.tool, t.tool_calls.c.trace_id),
                "models": distinct(t.model_requests.c.model, t.model_requests.c.trace_id),
                "names": distinct(t.traces.c.name, t.traces.c.trace_id),
            }

    @r.get("/traces/{ref}")
    def trace(ref: str, store: Scoped) -> dict[str, Any]:
        b = store.load(ref)
        return {"row": store.get_row(ref), "trace": b.trace, "totals": b.totals, "problems": b.problems[:100]}

    @r.get("/traces/{ref}/spans")
    def spans(
        ref: str,
        store: Scoped,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=2000)] = 500,
    ) -> dict[str, Any]:
        b = store.load(ref)
        return {"items": b.spans[offset : offset + limit], "total": len(b.spans)}

    @r.get("/traces/{ref}/events")
    def events(
        ref: str, store: Scoped, after_seq: int = -1, limit: Annotated[int, Query(ge=1, le=2000)] = 200
    ) -> dict[str, Any]:
        items = list(store.events(ref, after_seq=after_seq, limit=limit))
        return {"items": items, "next_after": items[-1].seq if len(items) == limit else None}

    @r.get("/traces/{ref}/graph")
    def graph(ref: str, store: Scoped) -> dict[str, Any]:
        return _graph(store, ref)

    @r.get("/traces/{ref}/diagnosis")
    def diagnosis(ref: str, store: Scoped) -> dict[str, Any]:
        b = store.load(ref)
        tid = b.trace.trace_id
        reports = [
            x
            for side in ("baseline_id", "candidate_id")
            for x in store.list_documents("regression_reports", limit=100, offset=0, **{side: tid})
        ]
        reports.sort(key=lambda x: -x["created_at"])
        return {
            "trace_id": tid, "findings": diagnose(b).findings,
            "evaluations": [e["data"] for e in store.list_documents("evaluations", trace_id=tid, limit=20)],
            "comparisons": [_report_row(x) for x in reports[:20]],
        }  # fmt: skip

    @r.post("/traces/{ref}/label")
    def label(ref: str, body: LabelBody, store: Scoped) -> Any:
        tid = store.resolve(ref)
        store.set_label(tid, body.label or None)
        return store.get_row(tid)

    @r.delete("/traces/{ref}")
    def delete(ref: str, store: Scoped) -> dict[str, bool]:
        store.delete_trace(ref)
        return {"deleted": True}

    @r.get("/artifacts/{sha}")
    def artifact(sha: str, store: Scoped) -> Response:
        data, _ = store.read_artifact(sha)
        # Always a download: recorded files must not run in this origin.
        return Response(
            data,
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{sha[:16]}.bin"'},
        )

    # -- analysis

    @r.post("/compare")
    def run_compare(body: CompareBody, store: Scoped) -> Any:
        # Rules that name Python code are only accepted from local files.
        rules = load_rules(body.rules, allow_python=False)
        return compare(body.baseline, body.candidate, rules=rules, store=store, save=body.save)

    @r.get("/reports")
    def reports(
        store: Scoped,
        kind: str | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> list[dict[str, Any]]:
        return [
            _report_row(x)
            for x in store.list_documents("regression_reports", kind=kind, limit=limit, offset=offset)
        ]

    @r.get("/reports/{report_id}")
    def report(report_id: str, store: Scoped) -> dict[str, Any]:
        doc = store.get_document("regression_reports", report_id)
        return {"row": _report_row(doc), "data": {**doc["data"], "id": report_id}}

    @r.get("/agents")
    def agents() -> list[dict[str, Any]]:
        return [
            {
                "name": n,
                "target": a.target,
                "description": a.description,
                "variables": a.variables,
                "live_allowed": a.live is not None and not cfg.offline,
            }
            for n, a in agents_of(cfg).items()
        ]

    @r.post("/replays")
    def run_replay(body: ReplayBody, store: Scoped) -> dict[str, Any]:
        agent = None
        if body.mode != "playback":
            if not body.agent:
                raise ConfigError("Choose an agent to re-run.")
            known = agents_of(cfg).get(body.agent)
            unknown = set(body.changes) - set(known.variables if known else ())
            if known and unknown:
                raise ConfigError(
                    f"Agent {body.agent!r} does not declare: {', '.join(sorted(unknown))}.",
                    hint="List it under `variables:` in faultline.yaml.",
                )
            agent = load_agent(cfg, body.agent)
        result = replay(
            body.trace,
            agent,
            mode=body.mode,
            changes=body.changes,
            overrides=body.tool_overrides,
            match=MatchPolicy(),
            store=store,
            save=True,
        )
        report = None
        if (
            body.mode != "playback"
            and result.bundle is not None
            and result.run.status in ("completed", "agent_error")
        ):
            report = compare(body.trace, result.bundle, store=store, save=True)
        return {"run": result.run, "report": report}

    @r.get("/replays")
    def replays(store: Scoped, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[dict[str, Any]]:
        return [
            {"id": x["id"], "created_at": x["created_at"], "run": {**x["data"], "id": x["id"]}}
            for x in store.list_documents("replay_runs", limit=limit)
        ]

    @r.post("/evaluate")
    def run_evaluate(body: EvaluateBody, store: Scoped) -> Any:
        result = evaluate(bundle=store.load(body.trace), rules=load_rules(body.rules, allow_python=False))
        store.save_evaluation(result)
        return result

    @r.get("/rules")
    def rules() -> list[dict[str, Any]]:
        return rule_catalog()

    # -- datasets and experiments

    @r.get("/datasets")
    def datasets(store: Scoped) -> list[dict[str, Any]]:
        d, i = t.datasets.c, t.dataset_items.c
        n = sa.select(sa.func.count()).where(i.dataset_id == d.id).scalar_subquery()
        q = sa.select(d.name, d.created_at, d.data, n).where(d.project == store.project).order_by(d.name)
        with store.engine.connect() as c:
            return [
                {
                    "name": x[0],
                    "created_at": x[1],
                    "description": x[2].get("description") or "",
                    "items": x[3],
                }
                for x in c.execute(q)
            ]

    @r.get("/datasets/{name}")
    def dataset(name: str, store: Scoped) -> dict[str, Any]:
        items = store.dataset_items(name)
        with store.engine.connect() as c:
            info = (
                c.scalar(
                    sa.select(t.datasets.c.data).where(
                        t.datasets.c.project == store.project, t.datasets.c.name == name
                    )
                )
                or {}
            )
        return {"name": name, "description": info.get("description") or "", "items": items}

    @r.get("/experiments")
    def experiments(store: Scoped) -> list[dict[str, Any]]:
        return [_experiment_row(x) for x in store.list_documents("experiments", limit=200)]

    @r.get("/experiments/{experiment_id}")
    def experiment(experiment_id: str, store: Scoped) -> dict[str, Any]:
        return {**store.get_document("experiments", experiment_id)["data"], "id": experiment_id}

    # -- settings

    @r.get("/settings")
    def settings(store: Scoped) -> dict[str, Any]:
        return {
            "home": str(store.home), "project": store.project, "database": store.engine.dialect.name,
            "policy": runtime.policy, "stats": store.stats(), "retention": cfg.retention, "server": server, "offline": cfg.offline,
        }  # fmt: skip

    @r.post("/maintenance/prune")
    def prune(body: PruneBody, store: Scoped) -> dict[str, int]:
        if body.older_than_days is None and body.keep_last is None:
            raise ConfigError("Say what to delete: older_than_days or keep_last.")
        if (body.older_than_days or 0) < 0 or (body.keep_last or 0) < 0:
            raise ConfigError("Retention limits cannot be negative.")
        return {
            "deleted": store.prune(
                older_than_days=body.older_than_days, keep_last=body.keep_last, dry_run=body.dry_run
            )
        }

    return r


def _report_row(x: dict[str, Any]) -> dict[str, Any]:
    d = x["data"]
    title = d.get("name") if x["kind"] == "regression_test" else next(
        (v["title"] for v in d.get("divergences", []) if v["id"] == d.get("first_meaningful")), d.get("summary")
    )  # fmt: skip
    return {k: x[k] for k in ("id", "created_at", "kind", "verdict", "baseline_id", "candidate_id")} | {
        "title": title or ""
    }


def _experiment_row(x: dict[str, Any]) -> dict[str, Any]:
    d = x["data"]
    return {
        "id": x["id"], "created_at": x["created_at"], "name": x["name"], "status": x["status"],
        "variants": [v["name"] for v in d.get("variants", [])], "tasks": len(d.get("tasks", [])), "trials": d.get("trials", 1),
    }  # fmt: skip


def _overview(store: Store, days: int) -> dict[str, Any]:
    c_ = t.traces.c
    since = time.time() - days * 86400
    q = sa.select(
        c_.trace_id,
        c_.started_at,
        c_.outcome,
        c_.status,
        c_.duration_ms,
        c_.input_tokens,
        c_.output_tokens,
        c_.cost_usd,
        c_.llm_calls,
    )
    q = q.where(c_.project == store.project, c_.started_at >= since)
    daily: dict[str, dict[str, Any]] = {}
    outcomes: Counter[str] = Counter()
    durations: list[float] = []
    tokens = cost = None
    missing = errors = n = 0
    with store.engine.connect() as c:
        for row in c.execution_options(yield_per=2000).execute(q):
            n += 1
            outcomes[row.outcome] += 1
            errors += row.status == Status.ERROR
            day = dt.datetime.fromtimestamp(row.started_at).date().isoformat()
            d = daily.setdefault(
                day, {"date": day, "success": 0, "failure": 0, "unknown": 0, "cost_usd": None}
            )
            d[row.outcome] += 1
            if row.duration_ms is not None:
                durations.append(row.duration_ms)
            if row.input_tokens is not None or row.output_tokens is not None:
                tokens = (tokens or 0) + (row.input_tokens or 0) + (row.output_tokens or 0)
            if row.cost_usd is not None:
                cost = (cost or 0.0) + row.cost_usd
                d["cost_usd"] = (d["cost_usd"] or 0.0) + row.cost_usd
            elif row.llm_calls:
                missing += 1
        failures = c.execute(
            sa.select(t.spans.c.error_type, sa.func.count())
            .join(t.traces, c_.trace_id == t.spans.c.trace_id)
            .where(c_.project == store.project, c_.started_at >= since, t.spans.c.error_type.is_not(None))
            .group_by(t.spans.c.error_type).order_by(sa.func.count().desc()).limit(10)
        ).all()  # fmt: skip
    reports = store.list_documents("regression_reports", kind="comparison", limit=200)
    cats: Counter[str] = Counter()
    for x in reports:
        first = next(
            (v for v in x["data"].get("divergences", []) if v["id"] == x["data"].get("first_meaningful")),
            None,
        )
        if first and x["created_at"] >= since:
            cats[first["category"]] += 1
    judged = outcomes["success"] + outcomes["failure"]
    durations.sort()
    return {
        "window_days": days, "traces": n, "success_rate": {"value": outcomes["success"] / judged, "n": judged} if judged else None,
        "unknown_outcomes": outcomes["unknown"], "errors": errors, "tokens": tokens, "cost_usd": cost, "cost_missing": missing,
        "latency_ms": {"p50": _pct(durations, 0.5), "p95": _pct(durations, 0.95)} if durations else None,
        "daily": sorted(daily.values(), key=lambda d: d["date"]),
        "failure_categories": [{"category": k, "count": v} for k, v in failures],
        "divergence_categories": [{"category": k, "count": v} for k, v in cats.most_common()],
        "recent_experiments": [_experiment_row(x) for x in store.list_documents("experiments", limit=5)],
        "recent_reports": [_report_row(x) for x in store.list_documents("regression_reports", limit=8)],
        "recent_traces": store.list_traces(limit=8).items,
    }  # fmt: skip


def _pct(sorted_values: list[float], q: float) -> float:
    pos = (len(sorted_values) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def _graph(store: Store, ref: str) -> dict[str, Any]:
    b = store.load(ref)
    if not b.spans:
        raise NotFoundError("This trace has no steps yet.")
    ex = extract(b, Normalizer())
    ops = ex.ops[:MAX_GRAPH_NODES]
    shown = {o.span.span_id for o in ops}
    containers = [
        s
        for s in b.spans
        if s.span_id not in shown
        and s.kind in (SpanKind.AGENT, SpanKind.TASK)
        and any(c.span_id in shown for c in b.children.get(s.span_id, []))
    ]
    start = b.trace.started_at
    nodes, edges = [], []
    lanes: dict[int | None, int] = defaultdict(int)
    for s in [*containers, *(o.span for o in ops)]:
        nodes.append({
            "id": s.span_id, "kind": s.kind, "name": s.name, "status": s.status, "side_effect": s.side_effect,
            "parent_id": s.parent_id, "lane": 0, "start_ms": max(0.0, (s.started_at - start) * 1e3), "duration_ms": s.duration_ms,
        })  # fmt: skip
    by_id = {n["id"]: n for n in nodes}
    ends = {s.span_id for s in containers}
    for o in ops:
        if o.group is not None:
            by_id[o.span.span_id]["lane"] = lanes[o.group]
            lanes[o.group] += 1
        if o.span.parent_id in ends:
            edges.append({"source": o.span.parent_id, "target": o.span.span_id, "type": "nested"})
        declared = set(o.span.depends_on)
        for d in sorted(ex.deps[o.i]):
            source = ex.ops[d].span.span_id
            if source in shown:
                edges.append(
                    {
                        "source": source,
                        "target": o.span.span_id,
                        "type": "declared" if source in declared else "data",
                    }
                )
    for s in containers:
        if s.parent_id in ends:
            edges.append({"source": s.parent_id, "target": s.span_id, "type": "nested"})
    # A step follows the previous one; parallel steps share their predecessors.
    previous: list[str] = []
    current: list[str] = []
    group: int | None = None
    for o in ops:
        if o.group is None or o.group != group:
            previous, current = current or previous, []
        group = o.group
        current.append(o.span.span_id)
        kind = "handoff" if o.kind is SpanKind.HANDOFF else "sequence"
        edges += [{"source": p, "target": o.span.span_id, "type": kind} for p in previous]
    return {"nodes": nodes, "edges": edges, "truncated": len(ex.ops) > len(ops)}
