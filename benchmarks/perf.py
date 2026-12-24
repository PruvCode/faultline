"""Speed, size and memory on this machine. Takes about half a minute.

uv run python -m benchmarks.perf"""

from __future__ import annotations

import platform
import subprocess
import sys
import tempfile
import time
import tracemalloc
from collections.abc import Callable
from pathlib import Path
from statistics import median
from typing import Any

import faultline
from faultline import tool, trace
from faultline.core.models import Event
from faultline.divergence import compare
from faultline.recorder.recorder import MemorySink
from faultline.sdk.runtime import runtime


@tool
def step(i: int, text: str) -> dict[str, Any]:
    return {"i": i, "text": text}


def _plain(i: int, text: str) -> dict[str, Any]:
    return {"i": i, "text": text}


TEXT = "an ordinary tool argument of about sixty characters in length"


def _best(fn: Callable[[], Any], repeats: int = 5) -> float:
    """Median seconds over a few repeats."""
    out = []
    for _ in range(repeats):
        t = time.perf_counter()
        fn()
        out.append(time.perf_counter() - t)
    return median(out)


def _loop(fn: Callable[..., Any], n: int) -> None:
    for i in range(n):
        fn(i, TEXT)


def _events(n: int, changed: int | None = None) -> list[Event]:
    sink = MemorySink()
    with trace("perf", sink=sink):
        for i in range(n):
            step(i, TEXT if i != changed else "something else entirely")
    return sink.events


def measure() -> dict[str, Any]:
    n = 5_000
    base = _best(lambda: _loop(_plain, n)) / n
    idle = _best(lambda: _loop(step, n)) / n
    results: dict[str, Any] = {"decorated_call_without_trace_us": (idle - base) * 1e6}
    with tempfile.TemporaryDirectory() as d:
        faultline.configure(home=d)

        def recorded() -> None:
            with trace("perf"):
                _loop(step, n)

        results["recorded_call_us"] = (_best(recorded) / n - base) * 1e6
        faultline.flush(60)
        t = time.perf_counter()
        for _ in range(4):
            recorded()
        faultline.flush(60)
        results["events_stored_per_second"] = 4 * (2 * n + 2) / (time.perf_counter() - t)
        store = runtime.store
        ref = store.list_traces(limit=1).items[0].trace_id
        results["load_10k_events_ms"] = _best(lambda: store.load(ref), 3) * 1e3
        size = sum(p.stat().st_size for p in Path(d).rglob("faultline.db*"))
        results["database_bytes_per_event"] = size / (9 * (2 * n + 2))
        runtime.close()
    from faultline.core.fold import fold

    for ops in (100, 1_000, 10_000):
        a, b = fold(_events(ops)), fold(_events(ops, ops // 2))
        results[f"compare_{ops}_steps_ms"] = _best(lambda a=a, b=b: compare(a, b), 3) * 1e3  # type: ignore[misc]
    from faultline import evaluate, rules

    checks = [
        rules.max_tool_calls(2000),
        rules.require_tool("step"),
        rules.before("step", "pay"),
        rules.no_duplicate_side_effects(),
    ]
    small = fold(_events(100))
    results["evaluations_per_second"] = 1 / _best(lambda: evaluate(bundle=small, rules=checks), 20)
    tracemalloc.start()
    compare(a, b)
    results["compare_10000_steps_peak_mb"] = tracemalloc.get_traced_memory()[1] / 1e6
    tracemalloc.stop()
    start = [sys.executable, "-c", "import faultline"]
    bare = [sys.executable, "-c", "pass"]
    run = lambda c: _best(lambda: subprocess.run(c, check=True), 5)  # noqa: E731
    results["import_ms"] = (run(start) - run(bare)) * 1e3
    return results


def machine() -> dict[str, str]:
    chip = platform.processor()
    if sys.platform == "darwin":
        chip = subprocess.run(
            ["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True
        ).stdout.strip()
    return {
        "cpu": chip,
        "system": f"{platform.system()} {platform.release()}",
        "python": platform.python_version(),
    }


if __name__ == "__main__":
    print(machine())
    for k, v in measure().items():
        print(f"{k:<36}{v:>12,.2f}")
