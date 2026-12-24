"""Moves events from application threads to storage.

Application threads only build an event and put it on a bounded queue. One
background thread redacts, batches and writes. When the queue is full the
producer waits (``backpressure="block"``) up to ``block_timeout``; only then, or
at once with ``backpressure="drop"``, is an event dropped, and every drop is
counted on the trace it belonged to.
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import queue
import threading
import time
import weakref
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

from ..core.errors import RecordingError
from ..core.fold import fold
from ..core.models import Event, EventType, Span, Totals, TraceBundle, compute_totals
from ..security.redaction import CapturePolicy

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

    from ..storage.store import Store

log = logging.getLogger("faultline")


class Sink(Protocol):
    policy: CapturePolicy
    strict: bool

    def put(self, e: Event) -> None: ...
    def dropped(self, trace_id: str) -> int: ...
    def note_error(self, where: str, exc: BaseException) -> None: ...
    def flush(self, timeout: float = 10.0) -> bool: ...


@dataclass
class RecorderStats:
    enqueued: int = 0
    written: int = 0
    dropped: int = 0
    spilled: int = 0
    batches: int = 0
    instrumentation_errors: int = 0


class MemorySink:
    """Keeps events in memory. Used for replay, experiments and tests."""

    def __init__(self, policy: CapturePolicy | None = None, *, strict: bool = True) -> None:
        self.policy = policy or CapturePolicy()
        self.strict = strict
        self.events: list[Event] = []
        self.errors: list[str] = []

    def put(self, e: Event) -> None:
        e.data = self.policy.clean(e.data)
        self.events.append(e)

    def dropped(self, trace_id: str) -> int:
        return 0

    def note_error(self, where: str, exc: BaseException) -> None:
        self.errors.append(f"{where}: {exc!r}")
        if self.strict:
            raise RecordingError(f"Instrumentation failed in {where}: {exc!r}") from exc

    def flush(self, timeout: float = 10.0) -> bool:
        return True

    def bundle(self) -> TraceBundle:
        return fold(self.events)


class _Flush:
    def __init__(self) -> None:
        self.done = threading.Event()


class Recorder:
    def __init__(
        self,
        store: Store,
        policy: CapturePolicy | None = None,
        *,
        strict: bool = False,
        queue_size: int = 10_000,
        batch_size: int = 500,
        flush_interval: float = 0.2,
        backpressure: Literal["block", "drop"] = "block",
        block_timeout: float = 5.0,
    ) -> None:
        self.store = store
        self.policy = policy or CapturePolicy()
        self.strict = strict
        self.batch_size = batch_size
        self.flush_interval = flush_interval
        self.backpressure = backpressure
        self.block_timeout = block_timeout
        self.queue_size = queue_size
        self.stats = RecorderStats()
        self._dropped: Counter[str] = Counter()
        self._failure: BaseException | None = None
        self._lock = threading.Lock()
        self._reset()
        _LIVE.add(self)

    def _reset(self) -> None:
        self._q: queue.Queue[Event | _Flush | None] = queue.Queue(self.queue_size)
        self._writer = EventWriter(self.store)
        self._thread: threading.Thread | None = None
        self._closed = False

    # -- producer side -----------------------------------------------------------

    def put(self, e: Event) -> None:
        if self._thread is None:
            self._start()
        control = e.type in (EventType.TRACE_START, EventType.TRACE_END)
        try:
            if self.backpressure == "drop" and not control:
                self._q.put_nowait(e)
            else:
                # Losing a start or end event would cost the whole trace.
                self._q.put(e, timeout=60 if control else self.block_timeout)
            self.stats.enqueued += 1
        except queue.Full:
            with self._lock:
                self.stats.dropped += 1
                self._dropped[e.trace_id] += 1
                first = self.stats.dropped == 1
            if self.strict:
                raise RecordingError("Event queue is full; strict mode does not drop events") from None
            if first:
                log.warning("faultline: event queue full, dropping events; the count is stored on the trace")

    def dropped(self, trace_id: str) -> int:
        with self._lock:
            return self._dropped.pop(trace_id, 0)

    def note_error(self, where: str, exc: BaseException) -> None:
        self.stats.instrumentation_errors += 1
        if self.strict:
            raise RecordingError(f"Instrumentation failed in {where}: {exc!r}") from exc
        if self.stats.instrumentation_errors == 1:
            log.warning(
                "faultline: instrumentation error in %s (%r); the application was not affected", where, exc
            )

    def flush(self, timeout: float = 10.0) -> bool:
        """Wait until everything queued so far is stored."""
        if self._thread is None or not self._thread.is_alive():
            return self._q.empty()
        marker = _Flush()
        try:
            self._q.put(marker, timeout=timeout)
        except queue.Full:
            return False
        ok = marker.done.wait(timeout)
        if self.strict and self._failure is not None:
            failure, self._failure = self._failure, None
            raise RecordingError(f"Events could not be stored: {failure}") from failure
        return ok

    def close(self, timeout: float = 10.0) -> None:
        if self._closed:
            return
        self._closed = True
        if self._thread is not None and self._thread.is_alive():
            self._q.put(None, timeout=timeout)
            self._thread.join(timeout)
            if self._thread.is_alive():
                log.warning("faultline: shutdown timed out with about %d events unwritten", self._q.qsize())
        self._thread = None

    # -- writer side ----------------------------------------------------------------

    def _start(self) -> None:
        with self._lock:
            if self._thread is None:
                self._closed = False
                self._thread = threading.Thread(target=self._run, name="faultline-recorder", daemon=True)
                self._thread.start()

    def _run(self) -> None:
        stop = False
        while not stop:
            batch: list[Event] = []
            flushes: list[_Flush] = []
            item = self._q.get()
            deadline = time.monotonic() + self.flush_interval
            while True:
                if item is None:
                    stop = True
                    break
                if isinstance(item, _Flush):
                    flushes.append(item)
                    break
                batch.append(item)
                if len(batch) >= self.batch_size:
                    break
                try:
                    item = self._q.get(timeout=max(0.0, deadline - time.monotonic()))
                except queue.Empty:
                    break
            if batch:
                self._write(batch)
            for f in flushes:
                f.done.set()

    def _write(self, batch: list[Event]) -> None:
        try:
            for e in batch:
                e.data = self.policy.clean(e.data)
            self._writer.write(batch)
            self.stats.written += len(batch)
            self.stats.batches += 1
        except Exception as exc:
            self._failure = exc
            self._spill(batch, exc)

    def _spill(self, batch: Sequence[Event], exc: BaseException) -> None:
        """The database refused a batch: keep it in a file instead of losing it."""
        try:
            d = self.store.home / "spill"
            d.mkdir(exist_ok=True, mode=0o700)
            for e in batch:
                e.data = self.policy.clean(e.data)
                with (d / f"{e.trace_id}.jsonl").open("a") as f:
                    f.write(json.dumps(e.model_dump(mode="json")) + "\n")
            self.stats.spilled += len(batch)
            log.error("faultline: storage failed (%s); %d events saved under %s", exc, len(batch), d)
        except Exception as second:
            with self._lock:
                self.stats.dropped += len(batch)
                for e in batch:
                    self._dropped[e.trace_id] += 1
            log.error(
                "faultline: storage failed (%s) and spilling failed (%s); %d events lost",
                exc,
                second,
                len(batch),
            )


class EventWriter:
    """Writes batches and maintains the span index incrementally."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self._head: dict[str, Event] = {}
        self._open: dict[tuple[str, str], Event] = {}

    def write(self, batch: Sequence[Event]) -> None:
        # State changes are applied only after the transaction commits.
        head, opened, closed, ended = dict(self._head), dict(self._open), set(), []
        rows: dict[tuple[str, str], Span] = {}
        starts: list[Event] = []
        for e in batch:
            if e.type is EventType.TRACE_START:
                head[e.trace_id] = e
                starts.append(e)
            elif e.type is EventType.SPAN_START and e.span_id:
                opened[(e.trace_id, e.span_id)] = e
                rows[(e.trace_id, e.span_id)] = self._span([e])
            elif e.type is EventType.SPAN_END and e.span_id:
                key = (e.trace_id, e.span_id)
                if start := opened.get(key):
                    rows[key] = self._span([start, e])
                    closed.add(key)
            elif e.type is EventType.TRACE_END:
                ended.append(e)

        def run(c: Connection) -> None:
            for e in starts:
                self.store.insert_trace_row(c, fold([e]).trace)
            self.store.insert_events(c, batch)
            self.store.index_spans(c, rows.values())
            for e in ended:
                if start := head.get(e.trace_id):
                    self.store.finish_trace_row(c, fold([start, e]).trace, _totals(c, self.store, e.trace_id))

        self.store.write(run)
        for key in closed:
            opened.pop(key, None)
        done = {e.trace_id for e in ended}
        self._head = {k: v for k, v in head.items() if k not in done}
        self._open = {k: v for k, v in opened.items() if k[0] not in done}

    @staticmethod
    def _span(events: list[Event]) -> Span:
        return fold(events).spans[0]


def _totals(c: Connection, store: Store, trace_id: str) -> Totals:
    import sqlalchemy as sa

    from ..storage import schema as t

    s, m = t.spans.c, t.model_requests.c
    totals = compute_totals([])
    q = sa.select(s.kind, sa.func.count(), sa.func.sum(sa.case((s.status == "error", 1), else_=0)))
    for kind, n, errs in c.execute(q.where(s.trace_id == trace_id).group_by(s.kind)):
        totals.spans += n
        totals.errors += int(errs or 0)
        if kind in ("tool", "retrieval"):
            totals.tool_calls += n
        elif kind == "llm":
            totals.llm_calls += n
    q2 = sa.select(sa.func.sum(m.input_tokens), sa.func.sum(m.output_tokens), sa.func.sum(m.cost_usd))
    totals.input_tokens, totals.output_tokens, totals.cost_usd = c.execute(
        q2.where(m.trace_id == trace_id)
    ).one()
    return totals


_LIVE: weakref.WeakSet[Recorder] = weakref.WeakSet()


@atexit.register
def _close_all() -> None:
    for r in list(_LIVE):
        r.close()


def _after_fork() -> None:
    # The writer thread does not survive fork; the child starts its own.
    for r in list(_LIVE):
        r._lock = threading.Lock()
        r._reset()
        r.store.engine.dispose(close=False)


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)
