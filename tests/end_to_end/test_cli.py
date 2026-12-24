"""The installed command, run as a user runs it."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

EXE = Path(sys.executable).with_name("faultline")


def cli(*args, cwd, code=0, **env):
    p = subprocess.run([EXE, *map(str, args)], cwd=cwd, capture_output=True, text=True, timeout=120,
                       env={**os.environ, "NO_COLOR": "1", "COLUMNS": "200", **env})  # fmt: skip
    assert p.returncode == code, f"{args}: exit {p.returncode}\n{p.stdout}\n{p.stderr}"
    assert "Traceback" not in p.stderr, p.stderr
    return p.stdout + p.stderr


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    d = tmp_path_factory.mktemp("project")
    cli("init", cwd=d)
    cli("demo", "--quick", "--directory", d / "faultline_tests", cwd=d)
    return d


def test_demo_story(tmp_path):
    out = cli("demo", cwd=tmp_path)
    for text in ("First meaningful divergence: check_refund_eligibility was not called", "supports this step as the cause",
                 "refunded $120.00", "PASS", "inconclusive"):  # fmt: skip
        assert text in out


def test_reading_commands(project):
    assert "candidate" in cli("traces", cwd=project)
    assert "issue_refund" in cli("inspect", "candidate", cwd=project)
    assert "missing_prerequisite" in cli("diagnose", "candidate", cwd=project)
    assert json.loads(cli("compare", "baseline", "candidate", "--json", cwd=project))["verdict"] == "diverged"
    assert "trace.start" in cli("playback", "candidate", cwd=project)


def test_exit_codes(project):
    cli("evaluate", "candidate", "--rule", "outcome_success", cwd=project, code=1)
    cli("evaluate", "baseline", "--rule", "outcome_success", cwd=project)
    cli("compare", "baseline", "nope", cwd=project, code=2)
    cli("evaluate", "baseline", "--rule", "no_such_rule", cwd=project, code=2)
    cli("nonsense", cwd=project, code=2)


def test_regression_gate(project):
    out = cli("test", "--junit", "junit.xml", cwd=project, code=1)
    assert "FAIL" in out and 'failures="1"' in (project / "junit.xml").read_text()
    spec = project / "faultline_tests/refund-policy.yaml"
    broken = spec.read_text()
    spec.write_text(broken.replace("prompt: v2", "prompt: v3"))
    assert "1 of 1 passed" in cli("test", cwd=project)
    spec.write_text(broken)


def test_replay_and_simulate(project):
    assert "IDENTICAL" in cli("replay", "candidate", "--agent", "demo-refund", cwd=project)
    assert "10 calls run for real" in cli(
        "replay", "candidate", "--agent", "demo-refund", "--set", "prompt=v3", cwd=project
    )
    assert "get_order failed" in cli("simulate", "--fault", "timeout:get_order", cwd=project)
    cli("simulate", "--fault", "melt:get_order", cwd=project, code=2)


@pytest.mark.parametrize("fmt", ["jsonl", "otlp"])
def test_export_and_import(project, tmp_path, fmt):
    f = tmp_path / "t.out"
    cli("export", "candidate", "--format", fmt, "-o", f, cwd=project)
    cli("--home", tmp_path / "h", "import", f, "--label", "in", cwd=tmp_path)
    assert "issue_refund" in cli("--home", tmp_path / "h", "inspect", "in", cwd=tmp_path)


def test_report(project):
    text = cli("report", "baseline", "candidate", cwd=project)
    assert "Markdown" in cli("report", "baseline", "candidate", "-o", "x.html", cwd=project, code=2)
    assert text.startswith("## ") and "| Outcome |" in text


def test_record_and_clean(tmp_path):
    (tmp_path / "app.py").write_text(
        "import sys, faultline\n@faultline.tool\ndef add(a, b): return a + b\n@faultline.task\ndef job(): return add(1, 2)\n"
        "job(); sys.exit(3)\n"
    )
    out = cli("record", "--", sys.executable, "app.py", cwd=tmp_path, code=3)
    assert "Recorded 1 trace" in out
    assert "Would delete 1" in cli("clean", "--keep-last", "0", cwd=tmp_path)
    assert "Deleted 1" in cli("clean", "--keep-last", "0", "--yes", cwd=tmp_path)
    assert "No traces" in cli("traces", cwd=tmp_path)


def test_serve(project):
    port = 45_000 + os.getpid() % 10_000
    p = subprocess.Popen(
        [EXE, "serve", "--port", str(port)],
        cwd=project,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1) as r:
                    assert json.load(r)["status"] == "ok"
                break
            except OSError:
                assert p.poll() is None, p.stdout.read()
                time.sleep(0.1)
        else:
            pytest.fail("the server did not start")
        assert "already in use" in cli("serve", "--port", port, cwd=project, code=2)
    finally:
        p.terminate()
        p.wait(10)


def test_help_names_every_command(tmp_path):
    out = cli("--help", cwd=tmp_path)
    for c in "init doctor demo serve record traces inspect playback replay compare diagnose evaluate test benchmark simulate export import report clean".split():
        assert re.search(rf"^\s+{c}\s", out, re.M), c
        cli(c, "--help", cwd=tmp_path)


def test_wrong_input_gives_a_message_not_a_traceback(project, tmp_path):
    for args in (
        ["compare", "baseline", "candidate", "--rule", "before: [a"],
        ["export", "baseline", "-o", str(tmp_path / "missing/x.jsonl")],
        ["serve", "--port", "99999"],
        ["--home", "/dev/null", "traces"],
        ["traces", "--status", "zz"],
        ["replay", "candidate", "--agent", "demo-refund", "--set", "nope=1"],
        ["replay", "candidate", "--agent", "demo-refund", "--set", "prompt=zzz"],
        ["replay", "candidate", "--agent", "demo-refund", "--respond", "get_order={bad"],
    ):
        assert "Traceback" not in cli(*args, cwd=project, code=2), args


def test_promote_needs_the_configuration_of_the_failing_run(project):
    script = (
        "import faultline as fl\nfl.configure(home='.faultline')\nwith fl.trace('t', label='bare'): pass\n"
    )
    subprocess.run([sys.executable, "-c", script], cwd=project, check=True)
    text = cli(
        "promote",
        "bare-test",
        "--baseline",
        "baseline",
        "--candidate",
        "bare",
        "--agent",
        "demo-refund",
        cwd=project,
        code=2,
    )
    assert "configuration" in text and not (project / "faultline_tests/bare-test.yaml").exists()
