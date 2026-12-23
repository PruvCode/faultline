"""Relational schema. ``events`` is the append-only source of truth; ``spans``,
``model_requests`` and ``tool_calls`` are indexes derived from it."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

metadata = sa.MetaData(
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s",
        "pk": "pk_%(table_name)s",
    }
)


def _project() -> sa.Column[str]:
    return sa.Column(
        "project", sa.String(128), sa.ForeignKey("projects.name", ondelete="CASCADE"), nullable=False
    )


def _trace(**kw: Any) -> sa.Column[str]:
    return sa.Column("trace_id", sa.String(64), sa.ForeignKey("traces.trace_id", ondelete="CASCADE"), **kw)


projects = sa.Table(
    "projects", metadata,
    sa.Column("name", sa.String(128), primary_key=True),
    sa.Column("created_at", sa.Float, nullable=False),
)  # fmt: skip

traces = sa.Table(
    "traces", metadata,
    sa.Column("trace_id", sa.String(64), primary_key=True),
    _project(),
    sa.Column("schema_version", sa.Integer, nullable=False),
    sa.Column("name", sa.String(512), nullable=False),
    sa.Column("label", sa.String(256)),
    sa.Column("session_id", sa.String(256)),
    sa.Column("experiment_id", sa.String(64), index=True),
    sa.Column("replay_of", sa.String(64)),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("outcome", sa.String(16), nullable=False),
    sa.Column("outcome_detail", sa.Text),
    sa.Column("started_at", sa.Float, nullable=False),
    sa.Column("duration_ms", sa.Float),
    sa.Column("span_count", sa.Integer, nullable=False, server_default="0"),
    sa.Column("tool_calls", sa.Integer, nullable=False, server_default="0"),
    sa.Column("llm_calls", sa.Integer, nullable=False, server_default="0"),
    sa.Column("error_count", sa.Integer, nullable=False, server_default="0"),
    sa.Column("input_tokens", sa.Integer),
    sa.Column("output_tokens", sa.Integer),
    sa.Column("cost_usd", sa.Float),
    sa.Column("dropped_events", sa.Integer, nullable=False, server_default="0"),
    sa.Column("writer_host", sa.String(256)),
    sa.Column("writer_pid", sa.Integer),
    sa.Column("tags", sa.JSON, nullable=False),
    sa.Index("ix_traces_project_started", "project", "started_at", "trace_id"),
    sa.Index("ix_traces_project_label", "project", "label"),
    sa.Index("ix_traces_project_name", "project", "name"),
)  # fmt: skip

events = sa.Table(
    "events", metadata,
    sa.Column("id", sa.BigInteger().with_variant(sa.Integer, "sqlite"), primary_key=True, autoincrement=True),
    _trace(nullable=False),
    sa.Column("seq", sa.Integer, nullable=False),
    sa.Column("event_id", sa.String(80), nullable=False),
    sa.Column("span_id", sa.String(64)),
    sa.Column("type", sa.String(32), nullable=False),
    sa.Column("ts", sa.Float, nullable=False),
    sa.Column("mono_ns", sa.BigInteger, nullable=False),
    sa.Column("schema_version", sa.Integer, nullable=False),
    sa.Column("data", sa.JSON, nullable=False),
    sa.UniqueConstraint("trace_id", "event_id"),
    sa.Index("ix_events_trace_seq", "trace_id", "seq"),
)  # fmt: skip

spans = sa.Table(
    "spans", metadata,
    _trace(primary_key=True),
    sa.Column("span_id", sa.String(64), primary_key=True),
    sa.Column("parent_id", sa.String(64)),
    sa.Column("start_seq", sa.Integer, nullable=False),
    sa.Column("kind", sa.String(16), nullable=False),
    sa.Column("name", sa.String(512), nullable=False),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("started_at", sa.Float, nullable=False),
    sa.Column("duration_ms", sa.Float),
    sa.Column("error_type", sa.String(256)),
    sa.Index("ix_spans_trace_seq", "trace_id", "start_seq"),
    sa.Index("ix_spans_kind_name", "kind", "name"),
)  # fmt: skip

_span_fk = lambda: sa.ForeignKeyConstraint(  # noqa: E731
    ["trace_id", "span_id"], ["spans.trace_id", "spans.span_id"], ondelete="CASCADE"
)

model_requests = sa.Table(
    "model_requests", metadata,
    sa.Column("trace_id", sa.String(64), primary_key=True),
    sa.Column("span_id", sa.String(64), primary_key=True),
    sa.Column("provider", sa.String(128)),
    sa.Column("model", sa.String(256), index=True),
    sa.Column("prompt_version", sa.String(256)),
    sa.Column("input_tokens", sa.Integer),
    sa.Column("output_tokens", sa.Integer),
    sa.Column("cached_tokens", sa.Integer),
    sa.Column("reasoning_tokens", sa.Integer),
    sa.Column("cost_usd", sa.Float),
    sa.Column("cost_source", sa.String(16), nullable=False),
    _span_fk(),
)  # fmt: skip

tool_calls = sa.Table(
    "tool_calls", metadata,
    sa.Column("trace_id", sa.String(64), primary_key=True),
    sa.Column("span_id", sa.String(64), primary_key=True),
    sa.Column("tool", sa.String(512), nullable=False, index=True),
    sa.Column("args_fingerprint", sa.String(32)),
    sa.Column("side_effect", sa.Boolean, nullable=False),
    sa.Column("attempt", sa.Integer, nullable=False),
    _span_fk(),
)  # fmt: skip

artifacts = sa.Table(
    "artifacts", metadata,
    sa.Column("sha256", sa.String(64), primary_key=True),
    sa.Column("size", sa.BigInteger, nullable=False),
    sa.Column("stored_size", sa.BigInteger, nullable=False),
    sa.Column("compression", sa.String(16), nullable=False),
    sa.Column("media_type", sa.String(128), nullable=False),
    sa.Column("created_at", sa.Float, nullable=False),
)  # fmt: skip

artifact_refs = sa.Table(
    "artifact_refs", metadata,
    _trace(primary_key=True),
    sa.Column("sha256", sa.String(64), sa.ForeignKey("artifacts.sha256"), primary_key=True, index=True),
)  # fmt: skip


def _document(name: str, *cols: Any) -> sa.Table:
    """Analysis results: a few indexed columns plus one JSON document."""
    return sa.Table(
        name, metadata,
        sa.Column("id", sa.String(64), primary_key=True),
        _project(),
        sa.Column("created_at", sa.Float, nullable=False),
        *cols,
        sa.Column("data", sa.JSON, nullable=False),
        sa.Index(f"ix_{name}_project_created", "project", "created_at"),
    )  # fmt: skip


evaluations = _document(
    "evaluations", _trace(nullable=False, index=True), sa.Column("passed", sa.Boolean, nullable=False)
)
evaluation_results = sa.Table(
    "evaluation_results", metadata,
    sa.Column("evaluation_id", sa.String(64), sa.ForeignKey("evaluations.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("position", sa.Integer, primary_key=True),
    sa.Column("rule", sa.String(256), nullable=False, index=True),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("message", sa.Text, nullable=False),
)  # fmt: skip
experiments = _document(
    "experiments",
    sa.Column("name", sa.String(256), nullable=False),
    sa.Column("status", sa.String(16), nullable=False),
)
datasets = _document(
    "datasets", sa.Column("name", sa.String(256), nullable=False), sa.UniqueConstraint("project", "name")
)
dataset_items = sa.Table(
    "dataset_items", metadata,
    sa.Column("dataset_id", sa.String(64), sa.ForeignKey("datasets.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("item_id", sa.String(256), primary_key=True),
    sa.Column("position", sa.Integer, nullable=False),
    sa.Column("data", sa.JSON, nullable=False),
)  # fmt: skip
replay_runs = _document(
    "replay_runs",
    _trace(nullable=False, index=True),
    sa.Column("result_trace_id", sa.String(64)),
    sa.Column("mode", sa.String(32), nullable=False),
    sa.Column("status", sa.String(32), nullable=False),
)
regression_reports = _document(
    "regression_reports",
    sa.Column("baseline_id", sa.String(64), index=True),
    sa.Column("candidate_id", sa.String(64), index=True),
    sa.Column("kind", sa.String(32), nullable=False),
    sa.Column("verdict", sa.String(32), nullable=False),
)
diagnoses = _document("diagnoses", _trace(nullable=False, index=True))

DOCUMENT_TABLES = {
    t.name: t for t in (evaluations, experiments, datasets, replay_runs, regression_reports, diagnoses)
}
