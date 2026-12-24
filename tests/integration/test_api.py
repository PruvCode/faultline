"""The HTTP API: contract, and what it refuses."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from faultline.api.server import create_app, run_server
from faultline.cli.experiments import demo_dataset
from faultline.core.config import FaultlineConfig
from faultline.core.errors import PermissionDeniedError
from faultline.datasets import save_to_store
from faultline.demo import refund_agent
from faultline.experiments import Variant, run_experiment
from faultline.sdk.runner import run_agent

W = {"X-Faultline-Client": "1"}
TASK = {"customer_id": "C-7", "order_id": "ORD-1042", "message": "refund <script>alert(1)</script>"}


def client(store, **kw):
    return TestClient(
        create_app(FaultlineConfig(), store, **kw), base_url="http://127.0.0.1", raise_server_exceptions=False
    )


@pytest.fixture
def filled(store):
    for label, prompt in (("good", "v1"), ("bad", "v2")):
        store.save_events(run_agent(refund_agent, TASK, {"prompt": prompt}, label=label).events)
    save_to_store(demo_dataset(), store)
    run_experiment(
        "prompts",
        refund_agent,
        demo_dataset(),
        [Variant("v1", {"prompt": "v1"}), Variant("v2", {"prompt": "v2"})],
        store=store,
    )
    return client(store)


def test_every_read_route(filled):
    exp = filled.get("/api/experiments").json()[0]["id"]
    for path in (
        "health", "projects", "overview?days=7", "traces?limit=5", "facets", "traces/bad", "traces/bad/spans", "traces/bad/events",
        "traces/bad/graph", "traces/bad/diagnosis", "reports", "agents", "replays", "rules", "datasets", "datasets/local-demo",
        "experiments", f"experiments/{exp}", "settings",
    ):  # fmt: skip
        r = filled.get(f"/api/{path}")
        assert r.status_code == 200, (path, r.text)
        assert (
            r.headers["content-security-policy"].startswith("default-src 'self'")
            and r.headers["cache-control"] == "no-store"
        )
    assert len(filled.get(f"/api/experiments/{exp}").json()["runs"]) == 10


def test_compare_save_and_read_back(filled):
    r = filled.post(
        "/api/compare", json={"baseline": "good", "candidate": "bad", "save": True}, headers=W
    ).json()
    assert r["verdict"] == "diverged"
    first = next(d for d in r["divergences"] if d["id"] == r["first_meaningful"])
    assert "check_refund_eligibility" in first["title"]
    row = filled.get("/api/reports").json()[0]
    assert filled.get(f"/api/reports/{row['id']}").json()["data"]["first_meaningful"] == r["first_meaningful"]


def test_replay_and_evaluate(filled):
    r = filled.post(
        "/api/replays",
        json={"trace": "bad", "mode": "counterfactual", "agent": "demo-refund", "changes": {"prompt": "v3"}},
        headers=W,
    )
    assert (
        r.status_code == 200
        and r.json()["run"]["status"] == "completed"
        and r.json()["report"]["verdict"] == "diverged"
    )
    r = filled.post("/api/evaluate", json={"trace": "bad", "rules": ["outcome_success"]}, headers=W).json()
    assert r["passed"] is False


def test_filters(filled):
    count = lambda q: len(filled.get(f"/api/traces?limit=100&{q}").json()["items"])  # noqa: E731
    assert count("") == 12 and count("outcome=failure") + count("outcome=success") == 12
    assert count("tool=issue_refund") > 0 and count("tool=nothing") == 0
    assert count("search=%25") == 0, "a wildcard is searched literally"


def test_refusals(filled):
    post = lambda path, body=None, headers=W, **kw: filled.post(
        f"/api/{path}", json=body or {}, headers=headers, **kw
    )  # noqa: E731
    assert post("compare", headers={}).status_code == 403
    assert (
        filled.post("/api/compare", content="{}", headers={**W, "Content-Type": "text/plain"}).status_code
        == 415
    )
    assert post("compare", {"baseline": "good"}).status_code == 422
    assert post("compare", {"baseline": "good", "candidate": "nope"}).status_code == 404
    assert post("replays", {"trace": "bad", "mode": "live", "agent": "demo-refund"}).status_code in (403, 422)
    assert post("evaluate", {"trace": "bad", "rules": [{"python": "os:getcwd"}]}).status_code == 422, (
        "no code by HTTP"
    )
    assert (
        filled.post(
            "/api/compare", content=b" " * (5 << 20), headers={**W, "Content-Type": "application/json"}
        ).status_code
        == 413
    )
    assert filled.get("/api/traces?limit=abc").status_code == 422
    assert filled.get("/api/nothing").status_code == 404
    assert filled.get("/api/artifacts/..%2F..%2Fetc").status_code in (404, 422)
    assert filled.delete("/api/traces/bad").status_code == 403


def test_dns_rebinding_is_refused(filled):
    for host in ("evil.example", "127.0.0.1.evil.example", "localhost.evil.example:4400", ""):
        assert filled.get("/api/traces", headers={"Host": host}).status_code in (400, 403), host
    for host in ("localhost:4400", "127.0.0.1:9", "[::1]:4400"):
        assert filled.get("/api/health", headers={"Host": host}).status_code == 200, host


def test_no_cross_origin_access(filled):
    r = filled.options(
        "/api/compare", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"}
    )
    assert "access-control-allow-origin" not in r.headers


def test_token(store):
    c = client(store, token="secret-token", remote=True)
    assert c.get("/api/health").status_code == 401
    assert c.get("/api/health", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.get("/api/health", headers={"Authorization": "Bearer secret-token"}).status_code == 200


def test_remote_binding_needs_a_token(store):
    for allow in (False, True):
        with pytest.raises(PermissionDeniedError):
            run_server(
                FaultlineConfig(), store, host="0.0.0.0", port=0, allow_remote=allow, open_browser=False
            )


def test_delete_and_label(filled):
    assert filled.post("/api/traces/good/label", json={"label": "golden"}, headers=W).status_code == 200
    assert filled.get("/api/traces/golden").status_code == 200
    assert filled.delete("/api/traces/golden", headers=W).json() == {"deleted": True}
    assert filled.get("/api/traces/golden").status_code == 404


def test_other_projects_are_invisible(filled):
    assert filled.get("/api/traces", headers={"X-Faultline-Project": "other"}).json()["items"] == []
    assert filled.get("/api/traces/good", headers={"X-Faultline-Project": "other"}).status_code == 404


def test_static_files_cannot_escape(filled):
    for p in ("/../../pyproject.toml", "/..%2f..%2fserver.py", "/%2e%2e/server.py"):
        r = filled.get(p)
        assert "uvicorn" not in r.text and "hatchling" not in r.text
