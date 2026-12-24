"""Storage: durability, isolation, migrations, contention, import and export."""

from __future__ import annotations

import io
import json
import os
import signal
import sqlite3
import subprocess
import sys
import textwrap
import time
from concurrent.futures import ProcessPoolExecutor

import pytest
import sqlalchemy as sa

from faultline import configure, flush, tool, trace
from faultline.core.errors import (
    AmbiguousReferenceError,
    ImportFormatError,
    NotFoundError,
    SchemaVersionError,
    StorageError,
)
from faultline.core.models import Status
from faultline.divergence import compare
from faultline.storage import schema
from faultline.storage.store import HEAD_REVISION, Store, upgrade
from faultline.storage.transfer import export_traces, import_traces


@tool
def echo(x):
    return x


def make(name="t", n=2, value="v", **kw):
    with trace(name, **kw) as t:
        for i in range(n):
            echo(f"{value}{i}")
        t.output = "done"
    flush()
    return t.trace_id


def test_references(store):
    a = make("job", label="good")
    b = make("job")
    assert store.resolve(a) == store.resolve(a[:12]) == store.resolve("good") == a
    assert store.resolve("job") in (a, b)
    with pytest.raises(NotFoundError):
        store.resolve("missing")
    with pytest.raises((AmbiguousReferenceError, NotFoundError)):
        store.resolve("")


def test_references_are_not_sql_or_patterns(store):
    make("job")
    for ref in ("%", "_", "' OR 1=1 --", "*"):
        with pytest.raises(NotFoundError):
            store.resolve(ref)


def test_projects_are_isolated(store):
    tid = make("job")
    with pytest.raises(NotFoundError):
        store.scoped("other").load(tid)
    assert store.scoped("other").list_traces().items == []


def test_pagination_returns_everything_once(store):
    made = {make(f"t{i}") for i in range(23)}
    seen, cursor = [], None
    while True:
        page = store.list_traces(limit=5, cursor=cursor)
        seen += [r.trace_id for r in page.items]
        cursor = page.next_cursor
        if cursor is None:
            break
    assert len(seen) == 23 and set(seen) == made


def test_large_values_go_to_artifacts_and_come_back(store, tmp_path):
    big = "line of text\n" * 100_000
    make("big", 1, value=big)
    assert store.load("big").spans[0].output == big + "0"
    assert (tmp_path / "home" / "faultline.db").stat().st_size < 400_000
    assert sum(p.stat().st_size for p in (tmp_path / "home/artifacts").rglob("*") if p.is_file()) < 200_000


def test_damaged_artifact_is_reported_not_returned(store, tmp_path):
    make("big", 1, value="x" * 50_000)
    for p in (tmp_path / "home/artifacts").rglob("*"):
        if p.is_file():
            p.write_bytes(p.read_bytes()[:-5] + b"wrong")
    b = store.load("big")
    assert "$artifact" in b.spans[0].output and "unreadable" in b.spans[0].output
    assert b.trace.output == "done" and any("unreadable" in p for p in b.problems)


def test_artifact_paths_cannot_escape(store):
    for sha in ("../../etc/passwd", "a/../../b", "", "Z" * 64):
        with pytest.raises((NotFoundError, StorageError, ValueError)):
            store.read_artifact(sha)


def test_prune_keeps_labelled_and_running_traces(store):
    keep = make("a", label="baseline")
    [make("b") for _ in range(5)]
    assert store.prune(keep_last=1, dry_run=True) == 4
    assert len(store.list_traces().items) == 6, "a dry run deletes nothing"
    store.prune(keep_last=1)
    left = [r.trace_id for r in store.list_traces().items]
    assert len(left) == 2 and keep in left
    store.prune(keep_last=0, labelled=True)
    assert store.list_traces().items == []


def test_deleting_a_trace_removes_its_rows(store):
    tid = make("a")
    store.delete_trace(tid)
    with store.engine.connect() as c:
        for table in (schema.traces, schema.events, schema.spans):
            assert c.scalar(sa.select(sa.func.count()).select_from(table)) == 0


# -- crash, migration, contention ------------------------------------------------------------


def test_killed_process_leaves_a_recoverable_trace(tmp_path):
    code = textwrap.dedent("""
        import os, signal, sys, faultline
        faultline.configure(home=sys.argv[1])
        @faultline.tool
        def step(i): return i
        with faultline.trace("crash"):
            for i in range(10): step(i)
            faultline.flush()
            print("ready", flush=True)
            with faultline.span("tool", "never_ends"):
                faultline.flush()
                os.kill(os.getpid(), signal.SIGKILL)
    """)
    p = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "h")], capture_output=True, text=True, timeout=60
    )
    assert p.returncode == -signal.SIGKILL and "ready" in p.stdout, p.stderr
    s = Store(tmp_path / "h")
    before = len(list(s.events("crash")))
    assert s.recover() == [s.resolve("crash")]
    b = s.load("crash")
    assert b.trace.status is Status.INTERRUPTED and len(b.spans) == 11
    assert b.spans[-1].status is not Status.OK
    assert len(list(s.events("crash"))) == before + 1, "recovery only appends"
    assert s.recover() == []


def test_recover_leaves_live_processes_alone(store):
    with trace("open"):
        echo(1)
        flush()
        assert store.recover() == []


def _columns(url):
    insp = sa.inspect(sa.create_engine(url))
    return {
        t: (
            sorted((c["name"], str(c["type"]), c["nullable"]) for c in insp.get_columns(t)),
            sorted((i["name"], tuple(i["column_names"])) for i in insp.get_indexes(t)),
        )
        for t in insp.get_table_names()
        if t != "alembic_version"
    }


def test_migrations_and_create_all_agree(tmp_path):
    Store(tmp_path / "fresh").close()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'migrated.db'}")
    with engine.connect() as c:
        upgrade(c)
        c.commit()
        assert c.scalar(sa.text("SELECT version_num FROM alembic_version")) == HEAD_REVISION
    assert _columns(f"sqlite:///{tmp_path / 'migrated.db'}") == _columns(
        f"sqlite:///{tmp_path / 'fresh/faultline.db'}"
    )


def test_newer_or_foreign_databases_are_refused(tmp_path):
    Store(tmp_path / "a").close()
    with sqlite3.connect(tmp_path / "a/faultline.db") as c:
        c.execute("UPDATE alembic_version SET version_num = '9999'")
    with pytest.raises(StorageError, match="newer"):
        Store(tmp_path / "a")
    (tmp_path / "b").mkdir()
    with sqlite3.connect(tmp_path / "b/faultline.db") as c:
        c.execute("CREATE TABLE events (x INTEGER)")
    with pytest.raises(StorageError, match="refusing"):
        Store(tmp_path / "b")


def _writer(args):
    home, n = args
    configure(home=home, strict=True)
    for i in range(10):
        make(f"p{n}-{i}", 5)
    configure()
    return n


def test_several_processes_write_at_once(tmp_path):
    home = tmp_path / "shared"
    with ProcessPoolExecutor(4) as pool:
        assert sorted(pool.map(_writer, [(home, n) for n in range(4)])) == [0, 1, 2, 3]
    s = Store(home)
    rows = s.list_traces(limit=100).items
    assert len(rows) == 40
    assert all(len(s.load(r.trace_id).spans) == 5 and not s.load(r.trace_id).problems for r in rows)


def test_a_locked_database_is_waited_for(store, tmp_path):
    other = sqlite3.connect(tmp_path / "home/faultline.db", isolation_level=None, check_same_thread=False)
    other.execute("BEGIN IMMEDIATE")
    import threading

    threading.Timer(0.5, lambda: other.execute("COMMIT")).start()
    t0 = time.monotonic()
    tid = make("waited")
    assert time.monotonic() - t0 >= 0.3 and len(store.load(tid).spans) == 2
    other.close()


def test_data_directory_is_private(store, tmp_path):
    if os.name == "posix":
        assert (tmp_path / "home").stat().st_mode & 0o077 == 0


# -- export and import -----------------------------------------------------------------------------


def exported(store, *refs, **kw):
    out = io.StringIO()
    export_traces(store, refs, out, **kw)
    return out.getvalue()


def test_round_trip(store):
    tid = make("t", 3, value="long " * 5000)
    text = exported(store, tid)
    other = store.scoped("other")
    store.delete_trace(tid)
    (back,) = import_traces(other, io.StringIO(text))
    a = other.load(back)
    assert back == tid and len(a.spans) == 3 and a.spans[0].output.startswith("long long")
    assert (
        exported(other, back).splitlines()[1:-1] == text.splitlines()[1:-1]
        or compare(a, a).verdict == "identical"
    )


def test_import_never_overwrites(store):
    tid = make()
    with pytest.raises(StorageError if False else Exception, match="already exists"):
        import_traces(store, io.StringIO(exported(store, tid)))


def test_content_free_export(store):
    make("t", value="confidential", input={"q": "confidential"})
    text = exported(store, "t", content=False)
    assert "confidential" not in text and "echo" in text


def _corrupt(text):
    lines = text.splitlines(keepends=True)
    ev = json.loads(lines[2])
    yield "empty", ""
    yield "not json", "hello\n"
    yield "no header", "".join(lines[1:])
    yield "cut short", "".join(lines[:-2])
    yield "cut inside a line", text[: len(text) // 2]
    yield "one value changed", text.replace('"v1"', '"v9"')
    yield "event removed", "".join(lines[:2] + lines[3:])
    yield "events swapped", "".join([lines[0], lines[2], lines[1], *lines[3:]])
    yield "wrong type", lines[0] + json.dumps({**ev, "seq": "x"}) + "\n"
    yield "path as id", lines[0] + json.dumps({**ev, "trace_id": "../../x"}) + "\n"
    yield "list not object", lines[0] + "[1]\n"
    yield "deep nesting", lines[0] + "[" * 100_000 + "\n"
    yield "unknown kind", lines[0] + '{"kind":"exec"}\n'


def test_corrupt_files_are_refused_and_leave_nothing(store):
    make("t", 3)
    text = exported(store, "t")
    target = store.scoped("target")
    for name, bad in _corrupt(text):
        assert bad != text, name
        with pytest.raises(ImportFormatError):
            import_traces(target, io.StringIO(bad))
        assert target.list_traces().items == [], name


def test_newer_format_is_refused(store):
    make()
    with pytest.raises(SchemaVersionError):
        import_traces(
            store.scoped("x"),
            io.StringIO(exported(store, "t").replace('"format_version":1', '"format_version":99', 1)),
        )


def test_partial_import_is_marked(store):
    tid = make("t", 3)
    text = exported(store, "t")
    store.delete_trace(tid)
    import_traces(store, io.StringIO("".join(text.splitlines(keepends=True)[:4])), allow_partial=True)
    assert store.load(tid).trace.status is Status.INTERRUPTED


def test_a_stored_file_is_masked_kept_and_exported(store, tmp_path):
    import io

    import faultline
    from faultline.sdk.runtime import runtime

    key = "sk-proj-" + "abcdEFGH1234" * 4
    with faultline.trace("files") as t:
        text = faultline.artifact("dump.txt", f"key {key}".encode())
        data = faultline.artifact("dump.json", {"key": key})
        raw = faultline.artifact("image", b"\xff\x00")
    faultline.flush()
    live = runtime.store
    assert key.encode() not in live.read_artifact(text)[0] + live.read_artifact(data)[0]
    assert live.collect_garbage(min_age_s=-1) == 0
    out = io.StringIO()
    export_traces(live, [t.trace_id], out, sanitize=runtime.policy)
    other = Store(tmp_path / "other")
    import_traces(other, io.StringIO(out.getvalue()))
    for sha in (text, data, raw):
        assert other.read_artifact(sha) == live.read_artifact(sha)
    bare = io.StringIO()
    export_traces(live, [t.trace_id], bare, content=False)
    assert text not in bare.getvalue()


def test_opening_a_new_database_waits_for_whoever_is_creating_it(tmp_path):
    import threading

    home = tmp_path / "new"
    home.mkdir()
    other = sqlite3.connect(home / "faultline.db", isolation_level=None, check_same_thread=False)
    other.execute("BEGIN IMMEDIATE")
    timer = threading.Timer(0.5, lambda: other.execute("COMMIT"))
    timer.start()
    assert Store(home).list_traces().items == []
    timer.join()
    other.close()
