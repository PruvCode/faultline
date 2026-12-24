"""Record two runs of a tiny agent and find where they part.

uv run python examples/quickstart.py"""

import faultline
from faultline import compare, tool
from faultline.sdk.runner import run_agent


@tool
def find_order(order_id: str) -> dict:
    return {"order_id": order_id, "total": 40}


@tool
def check_policy(order_id: str) -> dict:
    return {"max_refund": 20}


@tool(side_effect=True)
def issue_refund(order_id: str, amount: float) -> str:
    return "refunded"


def agent(order_id: str, config: dict) -> str:
    order = find_order(order_id)
    limit = check_policy(order_id)["max_refund"] if config["check"] else order["total"]
    issue_refund(order_id, min(order["total"], limit))
    faultline.outcome(limit <= 20, f"refunded {limit}")
    return f"I refunded {limit}."


if __name__ == "__main__":
    good = run_agent(agent, "A-1", {"check": True})
    bad = run_agent(agent, "A-1", {"check": False})
    report = compare(good.bundle, bad.bundle)
    first = report.get(report.first_meaningful)
    print(report.verdict)
    print(first.title)
    for e in first.evidence:
        print("-", e.text)
