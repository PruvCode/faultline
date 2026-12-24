"""Faults, a simulated customer and an isolated database, all offline.

uv run python examples/robustness.py"""

from faultline import tool, trace
from faultline.simulation import Fault, Sandbox, SimulatedUser, inject_faults, simulate


def main() -> None:
    with Sandbox(
        schema="CREATE TABLE orders (id TEXT, status TEXT);",
        rows={"orders": [{"id": "A-1", "status": "open"}]},
    ) as box:

        @tool(side_effect=True, retries=2, retry_on=(TimeoutError,))
        def cancel_order(order_id: str) -> str:
            with box.connect() as db:
                db.execute("UPDATE orders SET status = 'cancelled' WHERE id = ?", (order_id,))
            return "cancelled"

        def agent(message: str, history: list[dict[str, str]]) -> str:
            if "A-1" not in message:
                return "What is the order id?"
            return f"Your order is {cancel_order('A-1')}."

        user = SimulatedUser(
            objective="I want to cancel my order.",
            facts={"order id": "A-1"},
            success=lambda _: box.query("SELECT status FROM orders")[0]["status"] == "cancelled",
        )
        with trace("cancel"), inject_faults(Fault("timeout", "cancel_order")) as faults:
            result = simulate(agent, user)
        for turn in result.turns:
            print(f"{turn.role}: {turn.text}")
        print(f"success: {result.success}, faults injected: {len(faults.injected)}")


if __name__ == "__main__":
    main()
