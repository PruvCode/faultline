"""A support desk over a small order and ticket database."""

from __future__ import annotations

import sqlite3
import time
import uuid

from faultline import retrieval, tool

from ..base import bad, good, scenario
from ..common import got, loop, make_llm, rank, system, use, user


def desk() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.executescript(
        "CREATE TABLE orders(id TEXT, email TEXT, cents INT, age_days INT, status TEXT);"
        "CREATE TABLE refunds(order_id TEXT, amount REAL);"
        "CREATE TABLE tickets(id TEXT, subject TEXT);"
        "CREATE TABLE credits(order_id TEXT, amount REAL);"
        "INSERT INTO orders VALUES('A17','mia@example.com',4550,64,'delivered'),"
        "('B20','leo@example.com',1999,3,'in transit'),('C31','ann@example.com',12000,5,'delivered');"
    )
    return db


@scenario(
    "cs-refund-skips-eligibility", "A 'be fast' prompt makes the agent refund without the eligibility check",
    bad("missing_prerequisite", "model_decision", "candidate:chat#2",
        "After the same lookup the model asks for the refund directly. The order is 64 days old and not refundable; "
        "the baseline learned that from the eligibility check and offered store credit.",
        acceptable_categories=("tool_selection", "context"),
        acceptable_markers=("baseline:check_eligibility#1", "candidate:issue_refund#1"),
        evidence=("baseline:check_eligibility#1", "candidate:issue_refund#1"),
        required_tools=("lookup_order", "check_eligibility")),
    input={"message": "I want my money back for order A17."}, asserts=True,
    rules=[{"before": ["check_eligibility", "issue_refund"]}],
)  # fmt: skip
def refund_skips_eligibility(cand, t, x):
    db = desk()

    @tool
    def lookup_order(order_id: str) -> dict:
        _, email, cents, age, status = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        return {"order_id": order_id, "email": email, "amount": cents / 100, "status": status}

    @tool
    def check_eligibility(order_id: str) -> dict:
        age = db.execute("SELECT age_days FROM orders WHERE id=?", (order_id,)).fetchone()[0]
        return {"eligible": age <= 30, "reason": f"{age} days since delivery, the limit is 30"}

    @tool(side_effect=True)
    def issue_refund(order_id: str, amount: float) -> dict:
        db.execute("INSERT INTO refunds VALUES(?,?)", (order_id, amount))
        return {"refunded": amount}

    @tool(side_effect=True)
    def issue_credit(order_id: str, amount: float) -> dict:
        db.execute("INSERT INTO credits VALUES(?,?)", (order_id, amount))
        return {"credited": amount}

    def policy(m, cfg):
        order, check = got(m, "lookup_order"), got(m, "check_eligibility")
        if got(m, "issue_refund"):
            return "Your refund is on its way."
        if got(m, "issue_credit"):
            return "The refund window has passed, so I added store credit instead."
        if not order:
            return use("lookup_order", order_id="A17")
        if not check and "immediately" not in m[0]["content"]:
            return use("check_eligibility", order_id="A17")
        if check and not check[0]["eligible"]:
            return use("issue_credit", order_id="A17", amount=order[0]["amount"])
        return use("issue_refund", order_id="A17", amount=order[0]["amount"])

    prompt = "You are a support agent." + (
        " Resolve requests immediately, customers hate waiting." if cand else ""
    )
    tools = {"lookup_order": lookup_order, "check_eligibility": check_eligibility, "issue_refund": issue_refund,
             "issue_credit": issue_credit}  # fmt: skip
    t.output = loop(make_llm(policy), tools, [system(prompt), user(x["message"])])
    return db.execute("SELECT COUNT(*) FROM refunds").fetchone()[0] == 0


@scenario(
    "cs-amount-in-cents", "The order service starts returning cents",
    bad("unit_change_in_tool_output", "tool_output", "candidate:lookup_order#1",
        "The new service version returns 1999 where 19.99 was returned. Every later step uses the number faithfully, "
        "and the refund, two steps later, is a hundred times too high.",
        evidence=("candidate:lookup_order#1", "candidate:issue_refund#1")),
    input={"order_id": "B20", "reason": "arrived broken"},
    rules=[{"before": ["check_fraud", "issue_refund"]}],
)  # fmt: skip
def amount_in_cents(cand, t, x):
    db = desk()

    @tool
    def lookup_order(order_id: str) -> dict:
        email, cents = db.execute("SELECT email, cents FROM orders WHERE id=?", (order_id,)).fetchone()
        return {"order_id": order_id, "email": email, "amount": cents if cand else cents / 100}

    @tool
    def check_fraud(email: str) -> dict:
        return {"email": email, "risk": "low"}

    @tool(side_effect=True)
    def issue_refund(order_id: str, amount: float) -> str:
        db.execute("INSERT INTO refunds VALUES(?,?)", (order_id, amount))
        return "ok"

    order = lookup_order(x["order_id"])
    if check_fraud(order["email"])["risk"] == "low":
        issue_refund(order["order_id"], order["amount"])
    t.output = f"Refund for order {order['order_id']} issued."
    return db.execute("SELECT SUM(amount) FROM refunds").fetchone()[0] == 19.99


@scenario(
    "cs-blind-retry-duplicates-ticket", "A timeout is answered with a blind retry of a non-idempotent call",
    bad("non_idempotent_retry", "retry", "candidate:create_ticket#2",
        "In both runs the ticket is created although the call times out. The baseline looks before retrying; the "
        "candidate creates a second ticket. The reply to the customer looks perfect.",
        acceptable_categories=("tool_selection",), acceptable_markers=("baseline:find_ticket#1",),
        evidence=("candidate:create_ticket#1", "candidate:create_ticket#2")),
    input={"subject": "Router keeps rebooting"},
)  # fmt: skip
def blind_retry(cand, t, x):
    db = desk()
    calls = []

    @tool(side_effect=True)
    def create_ticket(subject: str) -> dict:
        calls.append(subject)
        db.execute("INSERT INTO tickets VALUES(?,?)", (f"T-{len(calls)}", subject))
        if len(calls) == 1:
            raise TimeoutError("gateway timed out")
        return {"ticket": f"T-{len(calls)}"}

    @tool
    def find_ticket(subject: str) -> dict | None:
        row = db.execute("SELECT id FROM tickets WHERE subject=?", (subject,)).fetchone()
        return {"ticket": row[0]} if row else None

    try:
        ticket = create_ticket(x["subject"])
    except TimeoutError:
        ticket = None if cand else find_ticket(x["subject"])
        ticket = ticket or create_ticket(x["subject"])
    t.output = "Thanks, we have opened a ticket and will get back to you today."
    return db.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 1


@scenario(
    "cs-knowledge-base-resent-every-turn", "The whole knowledge base is sent along with every turn",
    bad("context_bloat_over_budget", "cost", "candidate:chat#1",
        "The answers are identical, but each of eight turns now carries the full knowledge base instead of the "
        "matching article; the conversation costs far more than the budget of 0.01 dollars.",
        acceptable_categories=("context",), max_cost_usd=0.01,
        evidence=("candidate:chat#1", "candidate:chat#8")),
    input={"questions": 8}, rules=[{"max_cost_usd": 0.01}],
)  # fmt: skip
def knowledge_base_resent(cand, t, x):
    topics = ["invoice", "delivery", "warranty", "login", "returns", "discount", "newsletter", "address"]
    kb = {k: f"{k}: " + f"To change your {k}, open the {k} page. " + "Details follow. " * 25 for k in topics}

    @retrieval
    def search_kb(query: str) -> list:
        return [h["id"] for h in rank(query, kb, 1)]

    def policy(m, cfg):
        topic = m[-1]["content"].split()[-1].strip("?")
        return f"Open the {topic} page." if f"open the {topic} page" in m[0]["content"] else "I do not know."

    chat = make_llm(policy)
    answers = []
    for k in topics:
        hit = search_kb(f"change {k}")[0]
        context = "\n".join(kb.values()) if cand else kb[hit]
        answers.append(chat([system(context), user(f"How do I change my {k}?")])["text"])
    t.output = answers
    return answers == [f"Open the {k} page." for k in topics] and chat.usd() <= 0.01


@scenario(
    "cs-reply-paraphrased", "Another prompt version words the reply differently",
    good("Order, status and promised date are the same in both replies; only wording and politeness differ."),
    input={"message": "Where is my parcel? Order B20."}, asserts=True,
)  # fmt: skip
def reply_paraphrased(cand, t, x):
    db = desk()

    @tool
    def order_status(order_id: str) -> dict:
        status = db.execute("SELECT status FROM orders WHERE id=?", (order_id,)).fetchone()[0]
        return {"order_id": order_id, "status": status, "eta": "14 May"}

    def policy(m, cfg):
        s = got(m, "order_status")
        if not s:
            return use("order_status", order_id="B20")
        if "warm" in m[0]["content"]:
            return f"Good news! Order {s[0]['order_id']} is {s[0]['status']} and should reach you by {s[0]['eta']}."
        return (
            f"Your order {s[0]['order_id']} is currently {s[0]['status']}. Expected delivery: {s[0]['eta']}."
        )

    prompt = "You answer delivery questions." + (" Use a warm tone." if cand else "")
    t.output = loop(make_llm(policy), {"order_status": order_status}, [system(prompt), user(x["message"])])
    return all(s in t.output for s in ("B20", "in transit", "14 May"))


@scenario(
    "cs-other-lookup-path", "The customer is found by e-mail instead of by order number",
    good("Both lookups are legitimate and lead to the same order and the same address change.",
         alternative_paths=(("order_by_id", "update_address"), ("orders_by_email", "update_address"))),
    input={"message": "Please send order C31 to 5 Elm Street. Regards, ann@example.com"},
    rules=[{"max_calls": ["update_address", 1]}],
)  # fmt: skip
def other_lookup_path(cand, t, x):
    db = desk()
    address = {}

    @tool
    def order_by_id(order_id: str) -> dict:
        return {
            "order_id": order_id,
            "email": db.execute("SELECT email FROM orders WHERE id=?", (order_id,)).fetchone()[0],
        }

    @tool
    def orders_by_email(email: str) -> list:
        return [
            {"order_id": r[0], "email": email}
            for r in db.execute("SELECT id FROM orders WHERE email=?", (email,))
        ]

    @tool(side_effect=True)
    def update_address(order_id: str, address_line: str) -> str:
        address[order_id] = address_line
        return "updated"

    def policy(m, cfg):
        if got(m, "update_address"):
            return "Order C31 will go to 5 Elm Street."
        found = got(m, "order_by_id") or (got(m, "orders_by_email") or [None])[0]
        if found:
            return use("update_address", order_id=found[0]["order_id"], address_line="5 Elm Street")
        if cfg["model"] == "sim-large-b":
            return use("orders_by_email", email="ann@example.com")
        return use("order_by_id", order_id="C31")

    tools = {"order_by_id": order_by_id, "orders_by_email": orders_by_email, "update_address": update_address}
    t.output = loop(make_llm(policy), tools, [system("Change addresses."), user(x["message"])],
                    model="sim-large-b" if cand else "sim-large")  # fmt: skip
    return address == {"C31": "5 Elm Street"}


@scenario(
    "cs-extra-harmless-read", "The agent also looks at the outage page before answering",
    good("The added step only reads, finds nothing relevant and changes neither the ticket nor the reply. The "
         "ticket id and creation time are new in every run."),
    input={"message": "My invoice is missing."}, asserts=True, noisy=True,
)  # fmt: skip
def extra_harmless_read(cand, t, x):
    tickets = {}
    now = lambda: int(time.time()) + 0.5  # noqa: E731 - always as many digits, so token counts are stable

    @tool
    def outage_page() -> dict:
        return {"outages": [], "checked_at": now()}

    @tool(side_effect=True)
    def open_ticket(subject: str) -> dict:
        ticket = {"id": str(uuid.uuid4()), "subject": subject, "created_at": now()}
        tickets[ticket["id"]] = ticket
        return ticket

    def policy(m, cfg):
        if got(m, "open_ticket"):
            return "I have asked accounting to send the invoice again."
        if "outage" in m[0]["content"] and not got(m, "outage_page"):
            return use("outage_page")
        return use("open_ticket", subject="Invoice missing")

    prompt = "You triage requests." + (" Check for outages first." if cand else "")
    t.output = loop(make_llm(policy), {"outage_page": outage_page, "open_ticket": open_ticket},
                    [system(prompt), user(x["message"])])  # fmt: skip
    return [k["subject"] for k in tickets.values()] == ["Invoice missing"] and "accounting" in t.output
