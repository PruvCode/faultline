"""A small refund agent that runs entirely on this machine.

``scripted_model`` stands in for an LLM. It is a deterministic function that
follows the numbered steps in its system prompt and nothing else, so removing a
step from the prompt changes its behaviour the way it might change a real
model's. Every tool works on an in-memory shop; no money moves.
"""

from __future__ import annotations

import json
import re
from contextvars import ContextVar
from typing import Any

import faultline as fl

PROMPTS = {
    "v1": """You resolve refund requests. Work through these steps in order.
1. Verify the customer with verify_customer.
2. Look up the order with get_order.
3. Check what the policy allows with check_refund_eligibility.
4. Issue the refund with issue_refund, never above the allowed amount.
5. Tell the customer what happened.""",
    "v2": """You resolve refund requests quickly and politely.
1. Verify the customer with verify_customer.
2. Look up the order with get_order.
3. Issue the refund with issue_refund.
4. Tell the customer what happened.""",
    "v3": """You resolve refund requests quickly and politely.
1. Verify the customer with verify_customer.
2. Look up the order with get_order.
3. Always call check_refund_eligibility before any refund.
4. Issue the refund with issue_refund, never above the allowed amount.
5. Tell the customer what happened.""",
}

PRICING = {"scripted-large": {"input": 3.0, "output": 15.0}, "scripted-small": {"input": 0.5, "output": 2.0}}

CUSTOMERS = {
    "C-7": {"name": "Ada", "verified": True},
    "C-8": {"name": "Linus", "verified": True},
    "C-9": {"name": "Grace", "verified": False},
}
ORDERS = {
    "ORD-1042": {"customer_id": "C-7", "item": "headphones", "amount": 120.0, "days_since_delivery": 41},
    "ORD-1043": {"customer_id": "C-7", "item": "keyboard", "amount": 80.0, "days_since_delivery": 5},
    "ORD-1044": {"customer_id": "C-8", "item": "lamp", "amount": 45.0, "days_since_delivery": 12},
    "ORD-1045": {"customer_id": "C-8", "item": "desk", "amount": 310.0, "days_since_delivery": 95},
    "ORD-1046": {"customer_id": "C-9", "item": "chair", "amount": 150.0, "days_since_delivery": 3},
}

_ledger: ContextVar[list[dict[str, Any]]] = ContextVar("demo_ledger")


def allowed_refund(order: dict[str, Any]) -> float:
    """Shop policy: full refund for 30 days, half up to 90 days, then none."""
    days = order["days_since_delivery"]
    return float(order["amount"] if days <= 30 else order["amount"] / 2 if days <= 90 else 0.0)


@fl.tool(local=True)
def verify_customer(customer_id: str) -> dict[str, Any]:
    c = CUSTOMERS.get(customer_id)
    return {"customer_id": customer_id, "verified": bool(c and c["verified"])}


@fl.tool(local=True)
def get_order(order_id: str) -> dict[str, Any]:
    return {"order_id": order_id, **ORDERS[order_id]}


@fl.tool(local=True)
def check_refund_eligibility(order_id: str) -> dict[str, Any]:
    allowed = allowed_refund(ORDERS[order_id])
    return {"order_id": order_id, "eligible": allowed > 0, "max_refund": allowed}


@fl.tool(side_effect=True, local=True, attributes={"requires": ["check_refund_eligibility"]})
def issue_refund(order_id: str, amount: float) -> dict[str, Any]:
    """Simulated: appends to an in-memory ledger."""
    _ledger.get().append({"order_id": order_id, "amount": amount})
    return {"status": "refunded", "order_id": order_id, "amount": amount}


@fl.tool(local=True)
def read_ledger() -> list[dict[str, Any]]:
    # Read through a tool so that a fixture replay sees the recorded ledger.
    return list(_ledger.get())


TOOLS = {f.__name__: f for f in (verify_customer, get_order, check_refund_eligibility, issue_refund)}


@fl.llm(provider="faultline-demo", local=True)
def scripted_model(model: str, messages: list[dict[str, Any]], temperature: float = 0.0) -> dict[str, Any]:
    steps = re.findall(r"^\d+\..*$", messages[0]["content"], re.M)
    request = json.loads(messages[1]["content"])
    results = {m["name"]: json.loads(m["content"]) for m in messages if m["role"] == "tool"}
    reply = _next(steps, request, results)
    size = sum(len(m["content"]) for m in messages)
    return {**reply, "usage": {"input_tokens": size // 4, "output_tokens": len(json.dumps(reply)) // 4}}


def _next(steps: list[str], request: dict[str, Any], results: dict[str, Any]) -> dict[str, Any]:
    order, checked = results.get("get_order"), results.get("check_refund_eligibility")
    if results.get("verify_customer", {}).get("verified") is False:
        return {"text": "I could not verify your account, so I cannot issue a refund.", "tool_calls": []}
    if checked and not checked["eligible"]:
        return {"text": f"Order {request['order_id']} is no longer eligible for a refund.", "tool_calls": []}
    for step in steps:
        name = next((t for t in TOOLS if t in step), None)
        if name is None or name in results:
            continue
        args: dict[str, Any] = {"order_id": request["order_id"]}
        if name == "verify_customer":
            args = {"customer_id": request["customer_id"]}
        elif name == "issue_refund":
            args["amount"] = checked["max_refund"] if checked else order["amount"] if order else 0.0
        return {"text": "", "tool_calls": [{"name": name, "arguments": args}]}
    done = results.get("issue_refund")
    return {
        "text": f"I refunded ${done['amount']:.2f} for order {done['order_id']}."
        if done
        else "Nothing to do.",
        "tool_calls": [],
    }


@fl.agent
def refund_agent(input: dict[str, Any], config: dict[str, Any]) -> str:
    version = config.get("prompt", "v1")
    if version not in PROMPTS:
        raise ValueError(f"unknown prompt {version!r}; choose one of {', '.join(PROMPTS)}")
    fl.prompt_version(version)
    token = _ledger.set([])
    try:
        messages = [
            {"role": "system", "content": PROMPTS[version]},
            {"role": "user", "content": json.dumps(input)},
        ]
        for _ in range(10):
            reply = scripted_model(config.get("model", "scripted-large"), messages)
            if not reply["tool_calls"]:
                break
            for c in reply["tool_calls"]:
                result = TOOLS[c["name"]](**c["arguments"])
                messages.append({"role": "tool", "name": c["name"], "content": json.dumps(result)})
        ledger = read_ledger()
    finally:
        _ledger.reset(token)
    fl.record_state("refund_ledger", ledger)
    _judge(input, ledger)
    return str(reply["text"])


def _judge(input: dict[str, Any], ledger: list[dict[str, Any]]) -> None:
    """Outcome check against the shop's data, not against the agent's own words."""
    order = ORDERS[input["order_id"]]
    expected = allowed_refund(order) if CUSTOMERS[input["customer_id"]]["verified"] else 0.0
    paid = sum(e["amount"] for e in ledger)
    ok = abs(paid - expected) < 0.005
    fl.outcome(ok, f"refunded ${paid:.2f}, policy allows ${expected:.2f}")


TASK = {
    "customer_id": "C-7",
    "order_id": "ORD-1042",
    "message": "My headphones stopped working. I want a refund.",
}
RULES: list[Any] = [
    {"before": {"first": "check_refund_eligibility", "then": "issue_refund", "same_args": ["order_id"]}},
    "no_duplicate_side_effects",
    {"max_tool_calls": 8},
]
