"""An agent as FAULTLINE runs it: a function of (input, config)."""

import faultline as fl

ORDERS = {"A-1": {"total": 40, "refundable": 20}}


@fl.tool
def find_order(order_id: str) -> dict:
    return ORDERS[order_id]


@fl.tool
def check_policy(order_id: str) -> dict:
    return {"max_refund": ORDERS[order_id]["refundable"]}


@fl.tool(side_effect=True)
def issue_refund(order_id: str, amount: float) -> dict:
    return {"status": "refunded", "amount": amount}


@fl.llm(provider="local", model="keyword-script", local=True)
def decide(prompt: str, total: float) -> dict:
    """Stands in for a model. Replace the body with a real request."""
    return {
        "check_policy": "policy" in prompt,
        "usage": {"input_tokens": len(prompt.split()), "output_tokens": 1},
    }


PROMPTS = {"v1": "Refund the order. Check the policy first.", "v2": "Refund the order."}


def support_agent(task: dict, config: dict) -> dict:
    order = find_order(task["order_id"])
    amount = order["total"]
    if decide(PROMPTS[config.get("prompt", "v1")], amount)["check_policy"]:
        amount = min(amount, check_policy(task["order_id"])["max_refund"])
    issue_refund(task["order_id"], amount)
    fl.outcome(amount <= order["refundable"], f"refunded {amount}")
    return {"refunded": amount}
