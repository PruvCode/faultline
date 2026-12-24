"""Versioned JSONL export and import.

A file is a header, then for each trace its artifacts and events, then a footer
holding the event count and a digest, so truncation is detected. Importing only
ever parses JSON; nothing in a file is executed or imported as code.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import IO, Any

from pydantic import ValidationError

from ..core.errors import ImportFormatError, SchemaVersionError
from ..core.fold import fold
from ..core.models import SCHEMA_VERSION, Event, EventType, TraceBundle
from ..security.redaction import CapturePolicy
from .store import Store

FORMAT_VERSION = 1
MAX_LINE = 64 * 1024 * 1024
MAX_EVENTS = 2_000_000
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


def export_traces(
    store: Store,
    refs: Iterable[str],
    out: IO[str],
    *,
    sanitize: CapturePolicy | None = None,
    content: bool = True,
) -> int:
    """Write traces to ``out``. ``sanitize`` redacts again with another policy;
    ``content=False`` removes every input, output and artifact."""
    ids = [store.resolve(r) for r in refs]
    _line(
        out,
        {
            "kind": "header",
            "format": "faultline",
            "format_version": FORMAT_VERSION,
            "schema_version": SCHEMA_VERSION,
            "traces": len(ids),
        },
    )
    for tid in ids:
        digest, n = hashlib.sha256(), 0
        shas: set[str] = set()
        for e in store.events(tid, hydrate=sanitize is not None):
            if not content:
                e.data = _without_content(e.data)
            elif sanitize is not None:
                e.data = sanitize.clean(e.data)
            shas.update(_artifact_ids(e.data))
            body = json.dumps(
                {"kind": "event", **e.model_dump(mode="json")}, separators=(",", ":"), sort_keys=True
            )
            digest.update(body.encode())
            out.write(body + "\n")
            n += 1
        for sha in sorted(shas):
            data, media = store.read_artifact(sha)
            _line(
                out,
                {
                    "kind": "artifact",
                    "trace_id": tid,
                    "sha256": sha,
                    "media_type": media,
                    "data": base64.b64encode(data).decode(),
                },
            )
        _line(out, {"kind": "end", "trace_id": tid, "events": n, "sha256": digest.hexdigest()})
    return len(ids)


def _line(out: IO[str], obj: dict[str, Any]) -> None:
    out.write(json.dumps(obj, separators=(",", ":"), sort_keys=True) + "\n")


def _without_content(d: dict[str, Any]) -> dict[str, Any]:
    out = {
        k: v
        for k, v in d.items()
        if k not in ("input", "output", "data", "artifact", "metadata", "attributes")
    }
    if isinstance(out.get("error"), dict):
        out["error"] = {**out["error"], "message": ""}
    if isinstance(out.get("outcome"), dict):
        out["outcome"] = {**out["outcome"], "detail": None}
    return out


def _artifact_ids(data: dict[str, Any]) -> Iterator[str]:
    for v in data.values():
        if isinstance(v, dict) and isinstance(v.get("$artifact"), str):
            yield v["$artifact"]


def read_traces(
    source: IO[str] | Path | str, *, allow_partial: bool = False
) -> Iterator[tuple[list[Event], dict[str, tuple[bytes, str]]]]:
    """Yield (events, artifacts) for each trace in a file, after validating it."""
    if isinstance(source, str | Path):
        with Path(source).open(encoding="utf-8") as f:
            yield from read_traces(f, allow_partial=allow_partial)
        return
    n = 0
    header = False
    events: list[Event] = []
    blobs: dict[str, tuple[bytes, str]] = {}
    digest = hashlib.sha256()
    while True:
        line = source.readline(MAX_LINE + 1)
        if not line:
            break
        n += 1
        if len(line) > MAX_LINE:
            raise ImportFormatError(f"Line {n} is longer than {MAX_LINE} bytes.")
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except (ValueError, RecursionError) as e:
            if allow_partial and not line.endswith("\n"):
                break  # the writer stopped in the middle of this line
            raise ImportFormatError(f"Line {n} is not valid JSON: {e}") from e
        kind = obj.get("kind") if isinstance(obj, dict) else None
        if not header:
            _check_header(obj, kind)
            header = True
        elif kind == "event":
            digest.update(line.rstrip("\n").encode())
            events.append(_event(obj, n))
            if len(events) > MAX_EVENTS:
                raise ImportFormatError(f"The trace has more than {MAX_EVENTS} events.")
            if events[0].trace_id != events[-1].trace_id:
                raise ImportFormatError(
                    f"Line {n}: event belongs to another trace; the previous one has no end record."
                )
        elif kind == "artifact":
            sha, blob, media = _artifact(obj, n)
            blobs[sha] = (blob, media)
        elif kind == "end":
            if obj.get("events") != len(events) or obj.get("sha256") != digest.hexdigest():
                raise ImportFormatError(
                    f"Line {n}: trace content does not match its checksum; the file was changed or is incomplete."
                )
            yield events, blobs
            events, blobs, digest = [], {}, hashlib.sha256()
        else:
            raise ImportFormatError(f"Line {n}: unknown record kind {kind!r}.")
    if not header:
        raise ImportFormatError("The file is empty.")
    if events:
        if not allow_partial:
            raise ImportFormatError(
                "The file ends in the middle of a trace.", hint="Use --partial to import what is there."
            )
        yield events, blobs


def _check_header(obj: Any, kind: Any) -> None:
    if kind != "header" or obj.get("format") != "faultline":
        raise ImportFormatError(
            "This is not a FAULTLINE export (missing header).",
            hint="For OpenTelemetry data use --format otlp.",
        )
    for key, ours in (("format_version", FORMAT_VERSION), ("schema_version", SCHEMA_VERSION)):
        if not isinstance(obj.get(key), int) or obj[key] > ours:
            raise SchemaVersionError(
                f"The file has {key} {obj.get(key)}; this build reads up to {ours}.",
                hint="Upgrade faultline-ai.",
            )


def _event(obj: dict[str, Any], n: int) -> Event:
    try:
        e = Event.model_validate(obj)
    except ValidationError as err:
        raise ImportFormatError(f"Line {n}: invalid event ({err.errors()[0]['msg']}).") from err
    for v in (e.trace_id, e.span_id, e.data.get("parent_id")):
        if v is not None and not (isinstance(v, str) and _ID.fullmatch(v)):
            raise ImportFormatError(f"Line {n}: invalid identifier.")
    return e


def _artifact(obj: dict[str, Any], n: int) -> tuple[str, bytes, str]:
    try:
        blob = base64.b64decode(obj["data"], validate=True)
        sha = str(obj["sha256"])
    except (KeyError, TypeError, ValueError, binascii.Error) as e:
        raise ImportFormatError(f"Line {n}: invalid artifact record.") from e
    if hashlib.sha256(blob).hexdigest() != sha:
        raise ImportFormatError(f"Line {n}: artifact content does not match its hash.")
    return sha, blob, str(obj.get("media_type") or "application/octet-stream")[:128]


def import_traces(
    store: Store, source: IO[str] | Path | str, *, allow_partial: bool = False, label: str | None = None
) -> list[str]:
    done = []
    for events, blobs in read_traces(source, allow_partial=allow_partial):
        for blob, media in blobs.values():
            store.artifacts.put(blob, media)
        done.append(store_events(store, events, label))
    return done


def store_events(store: Store, events: list[Event], label: str | None = None) -> str:
    """Save foreign events, closing the trace if its end is missing."""
    if not any(e.type is EventType.TRACE_END for e in events):
        last = max(events, key=lambda e: e.seq)
        events = [*events, Event(
            event_id=f"{last.trace_id[:40]}-import-end", trace_id=last.trace_id, seq=last.seq + 1, type=EventType.TRACE_END,
            ts=last.ts, mono_ns=last.mono_ns, data={"status": "interrupted", "metadata": {"incomplete_import": True}},
        )]  # fmt: skip
    tid = store.save_events(events).trace.trace_id
    if label:
        store.set_label(tid, label)
    return tid


def load_file(path: Path | str) -> TraceBundle:
    """The single trace in an export, without a database. Used by CI tests."""
    traces = list(read_traces(path))
    if len(traces) != 1:
        raise ImportFormatError(f"{path} holds {len(traces)} traces; exactly one is needed here.")
    events, blobs = traces[0]
    for e in events:
        for k, v in e.data.items():
            if (
                isinstance(v, dict)
                and v.get("$artifact") in blobs
                and v.get("media_type") == "application/json"
            ):
                e.data[k] = json.loads(blobs[v["$artifact"]][0])
    return fold(events)
