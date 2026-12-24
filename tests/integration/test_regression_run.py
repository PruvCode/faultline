"""Regression tests that execute the agent."""

from __future__ import annotations

import socket
import sys

import pytest

from faultline.core.config import load_config
from faultline.regression.runner import run_case

AGENT = """
import socket
import faultline as fl

@fl.tool
def ask(port):
    socket.create_connection(("127.0.0.1", port), timeout=2).close()
    return "ok"

def agent(task, config):
    return ask(task)
"""


@pytest.mark.parametrize(("hosts", "status"), [("[]", "failed"), ("[127.0.0.1]", "passed")])
def test_only_listed_hosts_can_be_reached(tmp_path, monkeypatch, hosts, status):
    (tmp_path / "net_agent.py").write_text(AGENT)
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.delitem(sys.modules, "net_agent", raising=False)
    with socket.create_server(("127.0.0.1", 0)) as s:
        (tmp_path / "faultline.yaml").write_text(
            "version: 1\nagents: {a: {target: 'net_agent:agent'}}\n"
            f"tests: [{{name: t, agent: a, input: {s.getsockname()[1]}, rules: [{{require_success: ask}}], allow_hosts: {hosts}}}]\n"
        )
        cfg = load_config(tmp_path / "faultline.yaml")
        assert run_case(cfg.tests[0], cfg).status == status
