"""Local storage: SQLite by default, any SQLAlchemy URL if configured."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import random
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import OperationalError

from ..core.canonical import fingerprint
from ..core.errors import AmbiguousReferenceError, LimitExceededError, NotFoundError, StorageError
from ..core.fold import fold
from ..core.models import (
    SCHEMA_VERSION,
    EvaluationResult,
    Event,
    EventType,
    OutcomeStatus,
    Span,
    SpanKind,
    Status,
    Totals,
    Trace,
    TraceBundle,
    compute_totals,
    new_span_id,
)  # fmt: skip
from ..core.values import host_id
from . import schema as t
from .artifacts import ArtifactInfo, ArtifactStore, Compression

HEAD_REVISION = "0001"
DEFAULT_PROJECT = "default"
#: Event fields that may be moved to the artifact store when large.
_BULKY = ("input", "output", "data", "attributes", "metadata")


def default_home() -> Path:
    """$FAULTLINE_HOME, else the nearest ``.faultline`` upward, else ./.faultline."""
    if env := os.environ.get("FAULTLINE_HOME"):
        return Path(env).expanduser()
    cwd = Path.cwd()
    for p in (cwd, *cwd.parents):
        if (p / ".faultline").is_dir():
            return p / ".faultline"
    return cwd / ".faultline"


class TraceRow(BaseModel):
    trace_id: str
    project: str
    name: str
    label: str | None = None
    session_id: str | None = None
    experiment_id: str | None = None
    replay_of: str | None = None
    status: Status
    outcome: OutcomeStatus
    outcome_detail: str | None = None
    started_at: float
    duration_ms: float | None = None
    span_count: int = 0
    tool_calls: int = 0
    llm_calls: int = 0
    error_count: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    dropped_events: int = 0
    tags: list[str] = []


class Page(BaseModel):
    items: list[TraceRow]
    next_cursor: str | None = None


class Store:
    def __init__(
        self,
        home: Path | str | None = None,
        *,
        url: str | None = None,
        project: str = DEFAULT_PROJECT,
        compression: Compression = "zlib",
        inline_limit: int = 8192,
        hydrate_limit: int = 8 * 1024 * 1024,
    ) -> None:
        self.home = Path(home) if home is not None else default_home()
        self.project = project
        self.inline_limit = inline_limit
        self.hydrate_limit = hydrate_limit
        if not self.home.exists():
            self.home.mkdir(parents=True, mode=0o700, exist_ok=True)
            (self.home / ".gitignore").write_text("*\n")
        self.url = (
            url or os.environ.get("FAULTLINE_DATABASE_URL") or f"sqlite:///{self.home / 'faultline.db'}"
        )
        self.artifacts = ArtifactStore(self.home / "artifacts", compression)
        self.engine = _engine(self.url)
        self._migrate()

    def scoped(self, project: str) -> Store:
        """The same database seen through another project."""
        other = object.__new__(Store)
        other.__dict__.update(self.__dict__)
        other.project = project
        return other

    def close(self) -> None:
        self.engine.dispose()

    # -- transactions ------------------------------------------------------

    @property
    def is_sqlite(self) -> bool:
        return self.engine.dialect.name == "sqlite"

    def write[T](self, fn: Callable[[Connection], T], *, attempts: int = 8) -> T:
        """Run ``fn`` in one transaction, retrying while the database is locked."""
        for n in range(attempts):
            try:
                with self.engine.connect() as c:
                    if self.is_sqlite:
                        # Take the write lock up front: upgrading a read lock
                        # mid-transaction fails at once instead of waiting.
                        c.exec_driver_sql("BEGIN IMMEDIATE")
                    result = fn(c)
                    c.commit()
                    return result
            except OperationalError as e:
                if n == attempts - 1 or not _is_lock_error(e):
                    raise StorageError(f"Database write failed: {e.orig}") from e
                time.sleep(min(1.0, 0.02 * 2**n) * (0.5 + random.SystemRandom().random()))
        raise AssertionError("unreachable")

    def _migrate(self) -> None:
        def run(c: Connection) -> None:
            tables = set(sa.inspect(c).get_table_names())
            if "alembic_version" in tables:
                rev = c.scalar(sa.text("SELECT version_num FROM alembic_version"))
                if rev == HEAD_REVISION:
                    return
                if rev is not None and rev > HEAD_REVISION:
                    raise StorageError(
                        f"This database was written by a newer FAULTLINE (schema {rev}, this build has {HEAD_REVISION}).",
                        hint="Upgrade faultline-ai, or point FAULTLINE_HOME at a new directory.",
                    )
                upgrade(c)
            elif "events" in tables:
                raise StorageError(
                    "The database has FAULTLINE tables but no schema version; refusing to modify it."
                )
            else:
                # Equivalent to running every migration; a test checks that.
                t.metadata.create_all(c)
                c.execute(
                    sa.text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
                )
                c.execute(sa.text("INSERT INTO alembic_version VALUES (:r)"), {"r": HEAD_REVISION})

        with self.engine.connect() as c:
            with contextlib.suppress(sa.exc.DatabaseError):
                if c.scalar(sa.text("SELECT version_num FROM alembic_version")) == HEAD_REVISION:
                    return
        self.write(run)

    # -- writing executions --------------------------------------------------

    def upsert(self, c: Connection, table: sa.Table, rows: Sequence[dict[str, Any]]) -> None:
        if not rows:
            return
        if self.is_sqlite:
            from sqlalchemy.dialects.sqlite import insert
        else:
            from sqlalchemy.dialects.postgresql import insert  # type: ignore[assignment]
        stmt = insert(table)
        pk = [col.name for col in table.primary_key]
        values = {k: stmt.excluded[k] for k in rows[0] if k not in pk}
        stmt = (
            stmt.on_conflict_do_update(index_elements=pk, set_=values)
            if values
            else stmt.on_conflict_do_nothing()
        )
        c.execute(stmt, list(rows))

    def ensure_project(self, c: Connection, name: str) -> None:
        if not c.scalar(sa.select(t.projects.c.name).where(t.projects.c.name == name)):
            self.upsert(c, t.projects, [{"name": name, "created_at": time.time()}])

    def externalize(self, e: Event) -> tuple[dict[str, Any], list[ArtifactInfo]]:
        """Move large fields out of an event into content-addressed files."""
        infos: list[ArtifactInfo] = []
        data = e.data
        for key in _BULKY:
            v = data.get(key)
            if not isinstance(v, str | list | dict) or not v:
                continue
            if isinstance(v, dict) and "$artifact" in v:
                infos.extend(self._known_artifact(v))
                continue
            if isinstance(v, str) and len(v) * 4 < self.inline_limit:
                continue
            raw = json.dumps(v, ensure_ascii=True, separators=(",", ":")).encode()
            if len(raw) <= self.inline_limit:
                continue
            info = self.artifacts.put(raw, "application/json")
            infos.append(info)
            if data is e.data:
                data = dict(e.data)
            data[key] = {"$artifact": info.sha256, "size": info.size, "media_type": info.media_type}
        if e.type is EventType.SPAN_EVENT and data.get("name") == "artifact":
            ref = data.get("artifact")
            if isinstance(ref, dict) and "$artifact" in ref:
                infos.extend(self._known_artifact(ref))
        return data, infos

    def _known_artifact(self, ref: dict[str, Any]) -> list[ArtifactInfo]:
        media = str(ref.get("media_type") or "application/octet-stream")
        with contextlib.suppress(StorageError, NotFoundError):
            return [self.artifacts.put(self.artifacts.get(str(ref["$artifact"])), media)]
        return []

    def insert_events(self, c: Connection, events: Sequence[Event]) -> None:
        rows: list[dict[str, Any]] = []
        refs: dict[tuple[str, str], None] = {}
        infos: dict[str, ArtifactInfo] = {}
        for e in events:
            data, found = self.externalize(e)
            for i in found:
                infos[i.sha256] = i
                refs[(e.trace_id, i.sha256)] = None
            rows.append(
                {"trace_id": e.trace_id, "seq": e.seq, "event_id": e.event_id, "span_id": e.span_id,
                 "type": e.type.value, "ts": e.ts, "mono_ns": e.mono_ns, "schema_version": e.schema_version,
                 "data": data}
            )  # fmt: skip
        if rows:
            c.execute(t.events.insert(), rows)
        if infos:
            known = set(
                c.scalars(sa.select(t.artifacts.c.sha256).where(t.artifacts.c.sha256.in_(list(infos))))
            )
            now = time.time()
            self.upsert(c, t.artifacts, [
                {"sha256": i.sha256, "size": i.size, "stored_size": i.stored_size, "compression": i.compression,
                 "media_type": i.media_type, "created_at": now}
                for i in infos.values() if i.sha256 not in known
            ])  # fmt: skip
            self.upsert(c, t.artifact_refs, [{"trace_id": tid, "sha256": sha} for tid, sha in refs])

    def insert_trace_row(self, c: Connection, tr: Trace) -> None:
        self.ensure_project(c, tr.project)
        c.execute(t.traces.insert(), {
            "trace_id": tr.trace_id, "project": tr.project, "schema_version": tr.schema_version,
            "name": tr.name[:512], "label": tr.label, "session_id": tr.session_id,
            "experiment_id": tr.experiment_id, "replay_of": tr.replay_of, "status": tr.status.value,
            "outcome": tr.outcome.status.value, "outcome_detail": tr.outcome.detail, "started_at": tr.started_at,
            "duration_ms": tr.duration_ms, "dropped_events": tr.dropped_events,
            "writer_host": tr.environment.get("host"), "writer_pid": tr.environment.get("pid"), "tags": tr.tags,
        })  # fmt: skip

    def index_spans(self, c: Connection, spans: Iterable[Span]) -> None:
        base, models, tools = [], [], []
        for s in spans:
            key = {"trace_id": s.trace_id, "span_id": s.span_id}
            base.append(key | {
                "parent_id": s.parent_id, "start_seq": s.start_seq, "kind": s.kind.value, "name": s.name[:512],
                "status": s.status.value, "started_at": s.started_at, "duration_ms": s.duration_ms,
                "error_type": s.error.type[:256] if s.error else None,
            })  # fmt: skip
            if s.kind is SpanKind.LLM:
                m, u, cost = s.model, s.usage, s.cost
                models.append(key | {
                    "provider": m.provider if m else None, "model": m.model if m else None,
                    "prompt_version": m.prompt_version if m else None,
                    "input_tokens": u.input_tokens if u else None, "output_tokens": u.output_tokens if u else None,
                    "cached_tokens": u.cached_tokens if u else None,
                    "reasoning_tokens": u.reasoning_tokens if u else None,
                    "cost_usd": cost.usd if cost else None, "cost_source": cost.source if cost else "missing",
                })  # fmt: skip
            elif s.kind in (SpanKind.TOOL, SpanKind.RETRIEVAL):
                tools.append(key | {
                    "tool": s.name[:512], "args_fingerprint": fingerprint(s.input), "side_effect": s.side_effect,
                    "attempt": s.attempt,
                })  # fmt: skip
        self.upsert(c, t.spans, base)
        self.upsert(c, t.model_requests, models)
        self.upsert(c, t.tool_calls, tools)

    def finish_trace_row(self, c: Connection, tr: Trace, totals: Totals) -> None:
        c.execute(
            t.traces.update().where(t.traces.c.trace_id == tr.trace_id).values(
                status=tr.status.value, outcome=tr.outcome.status.value, outcome_detail=tr.outcome.detail,
                duration_ms=tr.duration_ms, dropped_events=tr.dropped_events, span_count=totals.spans,
                tool_calls=totals.tool_calls, llm_calls=totals.llm_calls, error_count=totals.errors,
                input_tokens=totals.input_tokens, output_tokens=totals.output_tokens, cost_usd=totals.cost_usd,
            )
        )  # fmt: skip

    def save_events(self, events: Sequence[Event], *, project: str | None = None) -> TraceBundle:
        """Store one complete execution (import, in-memory runs, benchmarks)."""
        bundle = fold(events)
        bundle.trace.project = project or self.project

        def run(c: Connection) -> None:
            if c.scalar(sa.select(t.traces.c.trace_id).where(t.traces.c.trace_id == bundle.trace.trace_id)):
                raise StorageError(f"Trace {bundle.trace.trace_id[:12]} already exists")
            self.insert_trace_row(c, bundle.trace)
            unique = list({e.event_id: e for e in events}.values())
            for i in range(0, len(unique), 1000):
                self.insert_events(c, unique[i : i + 1000])
            self.index_spans(c, bundle.spans)
            self.finish_trace_row(c, bundle.trace, bundle.totals)

        self.write(run)
        return bundle

    # -- reading executions ----------------------------------------------------

    def _scoped(self) -> sa.Select[Any]:
        return sa.select(*[t.traces.c[f] for f in TraceRow.model_fields]).where(
            t.traces.c.project == self.project
        )

    def resolve(self, ref: str) -> str:
        """Trace id from a full id, a unique id prefix, a label or a name.
        Labels and names resolve to the most recent match."""
        tc = t.traces.c
        with self.engine.connect() as c:
            base = sa.select(tc.trace_id).where(tc.project == self.project)
            if hit := c.scalar(base.where(tc.trace_id == ref)):
                return str(hit)
            for col in (tc.label, tc.name):
                if hit := c.scalar(base.where(col == ref).order_by(tc.started_at.desc()).limit(1)):
                    return str(hit)
            if len(ref) >= 4 and all(ch in "0123456789abcdef" for ch in ref):
                hits = c.scalars(base.where(tc.trace_id.startswith(ref)).limit(6)).all()
                if len(hits) == 1:
                    return str(hits[0])
                if hits:
                    raise AmbiguousReferenceError(
                        f"{ref!r} matches several traces: " + ", ".join(h[:12] for h in hits)
                    )
        raise NotFoundError(
            f"No trace matches {ref!r} in project {self.project!r}.",
            hint="List traces with: faultline traces",
        )

    def get_row(self, ref: str) -> TraceRow:
        tid = self.resolve(ref)
        with self.engine.connect() as c:
            row = c.execute(self._scoped().where(t.traces.c.trace_id == tid)).mappings().one()
        return TraceRow.model_validate(dict(row))

    def list_traces(
        self, *, limit: int = 50, cursor: str | None = None, search: str | None = None, status: str | None = None,
        outcome: str | None = None, tool: str | None = None, model: str | None = None,
        experiment_id: str | None = None, session_id: str | None = None, since: float | None = None,
    ) -> Page:  # fmt: skip
        tc = t.traces.c
        q = self._scoped()
        if search:
            q = q.where(sa.or_(
                tc.name.icontains(search, autoescape=True), tc.label.icontains(search, autoescape=True),
                tc.trace_id.startswith(search, autoescape=True), tc.outcome_detail.icontains(search, autoescape=True),
            ))  # fmt: skip
        for col, val in ((tc.status, status), (tc.outcome, outcome), (tc.experiment_id, experiment_id),
                         (tc.session_id, session_id)):  # fmt: skip
            if val:
                q = q.where(col == val)
        if since:
            q = q.where(tc.started_at >= since)
        if tool:
            q = q.where(
                tc.trace_id.in_(sa.select(t.tool_calls.c.trace_id).where(t.tool_calls.c.tool == tool))
            )
        if model:
            q = q.where(
                tc.trace_id.in_(
                    sa.select(t.model_requests.c.trace_id).where(t.model_requests.c.model == model)
                )
            )
        if cursor:
            ts, tid = _decode_cursor(cursor)
            q = q.where(sa.or_(tc.started_at < ts, sa.and_(tc.started_at == ts, tc.trace_id < tid)))
        limit = max(1, min(limit, 500))
        q = q.order_by(tc.started_at.desc(), tc.trace_id.desc()).limit(limit + 1)
        with self.engine.connect() as c:
            rows = [TraceRow.model_validate(dict(r)) for r in c.execute(q).mappings()]
        more = len(rows) > limit
        rows = rows[:limit]
        return Page(items=rows, next_cursor=_encode_cursor(rows[-1]) if more else None)

    def events(
        self, trace_id: str, *, after_seq: int = -1, limit: int | None = None, hydrate: bool = True
    ) -> Iterator[Event]:
        """Events in sequence order, streamed from the database."""
        tid = self.resolve(trace_id)
        ec = t.events.c
        q = (
            sa.select(
                ec.event_id,
                ec.trace_id,
                ec.span_id,
                ec.seq,
                ec.type,
                ec.ts,
                ec.mono_ns,
                ec.schema_version,
                ec.data,
            )
            .where(ec.trace_id == tid, ec.seq > after_seq)
            .order_by(ec.seq, ec.id)
        )
        if limit is not None:
            q = q.limit(limit)
        with self.engine.connect() as c:
            for row in c.execution_options(yield_per=1000).execute(q).mappings():
                e = Event.model_validate(dict(row))
                if hydrate:
                    self._hydrate(e)
                yield e

    def _hydrate(self, e: Event) -> None:
        for key in _BULKY:
            v = e.data.get(key)
            if isinstance(v, dict) and v.get("media_type") == "application/json" and "$artifact" in v:
                if v.get("size", 0) <= self.hydrate_limit:
                    try:
                        e.data[key] = json.loads(self.artifacts.get(v["$artifact"]))
                    except (NotFoundError, StorageError, LimitExceededError) as err:
                        # The rest of the trace is still worth reading.
                        e.data[key] = {**v, "unreadable": err.message}

    def load(self, ref: str) -> TraceBundle:
        tid = self.resolve(ref)
        lost: list[str] = []

        def noted() -> Iterator[Event]:
            for e in self.events(tid):
                for key in _BULKY:
                    v = e.data.get(key)
                    if isinstance(v, dict) and "$artifact" in v and "unreadable" in v:
                        lost.append(f"{key} of {e.type.value} {e.seq} is unreadable: {v['unreadable']}")
                yield e

        bundle = fold(noted())
        bundle.problems.extend(lost)
        bundle.trace.project = self.project
        return bundle

    def read_artifact(self, sha: str) -> tuple[bytes, str]:
        """Artifact content, only if a trace in this project refers to it."""
        q = (
            sa.select(t.artifacts.c.media_type)
            .join(t.artifact_refs, t.artifact_refs.c.sha256 == t.artifacts.c.sha256)
            .join(t.traces, t.traces.c.trace_id == t.artifact_refs.c.trace_id)
            .where(t.artifacts.c.sha256 == sha, t.traces.c.project == self.project)
            .limit(1)
        )
        with self.engine.connect() as c:
            media = c.scalar(q)
        if media is None:
            raise NotFoundError(f"Artifact {sha[:12]} not found in project {self.project!r}")
        return self.artifacts.get(sha), media

    def set_label(self, ref: str, label: str | None) -> None:
        tid = self.resolve(ref)
        self.write(
            lambda c: c.execute(t.traces.update().where(t.traces.c.trace_id == tid).values(label=label))
        )

    # -- analysis documents -----------------------------------------------------

    def save_document(
        self, table: str, data: BaseModel | dict[str, Any], *, id: str | None = None, **columns: Any
    ) -> str:
        tbl = t.DOCUMENT_TABLES[table]
        doc_id = id or new_span_id()
        body = data.model_dump(mode="json") if isinstance(data, BaseModel) else data
        row = {"id": doc_id, "project": self.project, "created_at": time.time(), "data": body, **columns}

        def run(c: Connection) -> None:
            self.ensure_project(c, self.project)
            owner = c.scalar(sa.select(tbl.c.project).where(tbl.c.id == doc_id))
            if owner is not None:
                if owner != self.project:
                    raise StorageError(f"{table} {doc_id} belongs to another project")
                row.pop("created_at")
                c.execute(tbl.update().where(tbl.c.id == doc_id).values(**row))
            else:
                c.execute(tbl.insert(), row)

        self.write(run)
        return doc_id

    def get_document(self, table: str, doc_id: str) -> dict[str, Any]:
        tbl = t.DOCUMENT_TABLES[table]
        with self.engine.connect() as c:
            row = (
                c.execute(sa.select(tbl).where(tbl.c.id == doc_id, tbl.c.project == self.project))
                .mappings()
                .first()
            )
        if row is None:
            raise NotFoundError(f"No {table} entry {doc_id!r}")
        return dict(row)

    def list_documents(
        self, table: str, *, limit: int = 100, offset: int = 0, **where: Any
    ) -> list[dict[str, Any]]:
        tbl = t.DOCUMENT_TABLES[table]
        q = sa.select(tbl).where(tbl.c.project == self.project)
        for k, v in where.items():
            if v is not None:
                q = q.where(tbl.c[k] == v)
        q = q.order_by(tbl.c.created_at.desc(), tbl.c.id).limit(max(1, min(limit, 1000))).offset(offset)
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(q).mappings()]

    def save_evaluation(self, result: EvaluationResult) -> str:
        eid = self.save_document("evaluations", result, trace_id=result.trace_id, passed=result.passed)
        rows = [
            {
                "evaluation_id": eid,
                "position": i,
                "rule": r.rule[:256],
                "status": r.status,
                "message": r.message,
            }
            for i, r in enumerate(result.results)
        ]
        self.write(lambda c: self.upsert(c, t.evaluation_results, rows))
        return eid

    def save_dataset(
        self, name: str, items: Sequence[tuple[str, dict[str, Any]]], info: dict[str, Any]
    ) -> str:
        """Create or replace a dataset by name."""

        def run(c: Connection) -> str:
            self.ensure_project(c, self.project)
            d = t.datasets
            old = c.scalar(sa.select(d.c.id).where(d.c.project == self.project, d.c.name == name))
            did = str(old) if old else new_span_id()
            row = {"id": did, "project": self.project, "name": name, "created_at": time.time(), "data": info}
            self.upsert(c, d, [row])
            c.execute(t.dataset_items.delete().where(t.dataset_items.c.dataset_id == did))
            if items:
                c.execute(t.dataset_items.insert(), [
                    {"dataset_id": did, "item_id": i, "position": n, "data": data} for n, (i, data) in enumerate(items)
                ])  # fmt: skip
            return did

        return self.write(run)

    def dataset_items(self, name: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            did = c.scalar(
                sa.select(t.datasets.c.id).where(
                    t.datasets.c.project == self.project, t.datasets.c.name == name
                )
            )
            if did is None:
                raise NotFoundError(f"No dataset named {name!r}")
            q = sa.select(t.dataset_items.c.data).where(t.dataset_items.c.dataset_id == did)
            return list(c.scalars(q.order_by(t.dataset_items.c.position)))

    # -- maintenance ---------------------------------------------------------------

    def projects(self) -> list[str]:
        with self.engine.connect() as c:
            return list(c.scalars(sa.select(t.projects.c.name).order_by(t.projects.c.name)))

    def recover(self, *, force: bool = False) -> list[str]:
        """Close traces whose recording process died. Appends an explicit
        ``trace.end`` marked ``recovered``; recorded events are not altered.

        Only this host's processes can be checked, so traces written elsewhere
        need ``force``."""
        tc = t.traces.c
        with self.engine.connect() as c:
            q = sa.select(tc.trace_id, tc.writer_host, tc.writer_pid).where(
                tc.status == "running", tc.project == self.project
            )
            open_rows = c.execute(q).all()
        host, done = host_id(), []
        for tid, whost, pid in open_rows:
            if not force and (whost != host or pid is None or _alive(pid)):
                continue
            evs = list(self.events(tid))
            last = evs[-1] if evs else None
            end = Event(
                event_id=f"{tid[:12]}-recovered", trace_id=tid, seq=(last.seq + 1) if last else 0,
                type=EventType.TRACE_END, ts=last.ts if last else time.time(), mono_ns=last.mono_ns if last else 0,
                schema_version=SCHEMA_VERSION,
                data={"status": "interrupted", "metadata": {"recovered": True}},
            )  # fmt: skip
            bundle = fold([*evs, end])

            def run(c: Connection, end: Event = end, bundle: TraceBundle = bundle) -> None:
                self.insert_events(c, [end])
                self.index_spans(c, bundle.spans)
                self.finish_trace_row(c, bundle.trace, compute_totals(bundle.spans))

            self.write(run)
            done.append(tid)
        return done

    def delete_trace(self, ref: str) -> None:
        tid = self.resolve(ref)
        self.write(lambda c: c.execute(t.traces.delete().where(t.traces.c.trace_id == tid)))

    def prune(
        self, *, older_than_days: float | None = None, keep_last: int | None = None, dry_run: bool = False,
        labelled: bool = False,
    ) -> int:  # fmt: skip
        """Delete traces outside the retention policy, then unreferenced artifacts.

        Someone named the labelled ones, usually as baselines, so they stay
        unless ``labelled`` is set.
        """
        tc = t.traces.c
        q = sa.select(tc.trace_id).where(tc.project == self.project, tc.status != "running")
        if not labelled:
            q = q.where(tc.label.is_(None))
        conds = []
        if older_than_days is not None:
            conds.append(tc.started_at < time.time() - older_than_days * 86400)
        if keep_last is not None:
            newest = (
                sa.select(tc.trace_id)
                .where(tc.project == self.project)
                .order_by(tc.started_at.desc())
                .limit(keep_last)
            )
            conds.append(tc.trace_id.not_in(newest))
        if not conds:
            return 0
        with self.engine.connect() as c:
            ids = list(c.scalars(q.where(sa.or_(*conds))))
        if not dry_run:
            for i in range(0, len(ids), 500):
                chunk = ids[i : i + 500]
                self.write(lambda c, chunk=chunk: c.execute(t.traces.delete().where(tc.trace_id.in_(chunk))))  # type: ignore[misc]
            self.collect_garbage()
        return len(ids)

    def collect_garbage(self, *, min_age_s: float = 3600) -> int:
        """Remove artifacts no trace refers to. Recent ones are kept because a
        writer stores the file before the row that refers to it."""
        cutoff = time.time() - min_age_s
        unused = sa.select(t.artifacts.c.sha256).where(
            t.artifacts.c.sha256.not_in(sa.select(t.artifact_refs.c.sha256)),
            t.artifacts.c.created_at <= cutoff,
        )

        def run(c: Connection) -> list[str]:
            shas = list(c.scalars(unused))
            for i in range(0, len(shas), 500):
                c.execute(t.artifacts.delete().where(t.artifacts.c.sha256.in_(shas[i : i + 500])))
            return shas

        shas = self.write(run)
        for sha in shas:
            self.artifacts.delete(sha)
        return len(shas)

    def stats(self) -> dict[str, Any]:
        with self.engine.connect() as c:
            n = c.scalar(
                sa.select(sa.func.count()).select_from(t.traces).where(t.traces.c.project == self.project)
            )
            ev = c.scalar(sa.select(sa.func.count()).select_from(t.events))
            size, stored = c.execute(
                sa.select(
                    sa.func.coalesce(sa.func.sum(t.artifacts.c.size), 0),
                    sa.func.coalesce(sa.func.sum(t.artifacts.c.stored_size), 0),
                )
            ).one()
        db = self.home / "faultline.db"
        return {
            "traces": n, "events_all_projects": ev, "artifact_bytes": int(size), "artifact_stored_bytes": int(stored),
            "database_bytes": db.stat().st_size if self.is_sqlite and db.exists() else None,
        }  # fmt: skip


def upgrade(c: Connection, revision: str = "head") -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations").replace("%", "%%"))
    cfg.set_main_option("path_separator", "os")
    cfg.attributes["connection"] = c
    command.upgrade(cfg, revision)


def _engine(url: str) -> Engine:
    dumps = lambda v: json.dumps(v, ensure_ascii=True, separators=(",", ":"))  # noqa: E731
    if not url.startswith("sqlite"):
        return sa.create_engine(url, json_serializer=dumps, pool_pre_ping=True)
    engine = sa.create_engine(
        url, json_serializer=dumps, connect_args={"timeout": 10, "check_same_thread": False}
    )

    @sa.event.listens_for(engine, "connect")
    def _pragmas(dbapi: Any, _: Any) -> None:
        dbapi.isolation_level = None  # transactions are opened explicitly
        cur = dbapi.cursor()
        for p in ("busy_timeout=10000", "synchronous=NORMAL", "foreign_keys=ON"):
            cur.execute(f"PRAGMA {p}")
        # SQLite does not apply the busy timeout to this switch, so processes that
        # open a new database at the same moment would fail at once.
        deadline = time.monotonic() + 10
        while True:
            try:
                cur.execute("PRAGMA journal_mode=WAL")
                break
            except sqlite3.OperationalError as e:
                if "locked" not in str(e) or time.monotonic() > deadline:
                    raise
                time.sleep(0.01 + 0.04 * random.SystemRandom().random())
        cur.close()

    return engine


def _is_lock_error(e: OperationalError) -> bool:
    text = str(e.orig).lower()
    return "locked" in text or "busy" in text or "deadlock" in text or "serialize" in text


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _encode_cursor(r: TraceRow) -> str:
    return base64.urlsafe_b64encode(f"{r.started_at!r}|{r.trace_id}".encode()).decode()


def _decode_cursor(s: str) -> tuple[float, str]:
    try:
        ts, tid = base64.urlsafe_b64decode(s.encode()).decode().split("|")
        return float(ts), tid
    except ValueError as e:
        raise StorageError("Invalid pagination cursor") from e
