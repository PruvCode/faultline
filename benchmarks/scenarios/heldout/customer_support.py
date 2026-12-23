"""A support desk: conversations, subscriptions, loyalty points."""

from __future__ import annotations

import asyncio

from faultline import record_state, retrieval, tool

from ..base import bad, good, scenario, unsure
from ..common import got, loop, make_llm, system, ticks, use, user


@scenario(
    "cs-promise-not-in-policy", "The reply promises something the policy does not contain",
    bad("unsupported_claim", "model_decision", "candidate:chat#3",
        "Tools and their results are the same. Only the final reply differs: it promises a free replacement for "
        "life, while the policy the model has just read grants two years.",
        acceptable_categories=("outcome",), acceptable_markers=("output",),
        evidence=("candidate:chat#3", "candidate:read_policy#1", "output")),
    input={"message": "My backpack strap tore. What can I expect?"}, asserts=True,
)  # fmt: skip
def promise_not_in_policy(cand, t, x):
    @tool
    def purchase_of(customer: str) -> dict:
        return {"product": "backpack", "bought": "8 months ago"}

    @retrieval
    def read_policy(topic: str) -> str:
        return "Torn straps are repaired free of charge within two years of purchase."

    def policy(m, cfg):
        if not got(m, "purchase_of"):
            return use("purchase_of", customer="c-5")
        if not got(m, "read_policy"):
            return use("read_policy", topic="torn strap")
        if cfg["temperature"] > 0.5:
            return "Sorry about the strap! We repair it for free, and we will replace the bag for life if it tears again."
        return "Sorry about the strap! We repair it for free, as your bag is less than two years old."

    t.output = loop(make_llm(policy), {"purchase_of": purchase_of, "read_policy": read_policy},
                    [system("Answer from the policy."), user(x["message"])], temperature=1.0 if cand else 0.2)  # fmt: skip
    return "free" in t.output and "for life" not in t.output


@scenario(
    "cs-two-chats-share-a-variable", "Two chats are served at once and one gets the other customer's balance",
    bad("shared_mutable_state", "tool_argument", "candidate:get_balance#1",
        "The current customer is kept in a shared variable. When both chats are served concurrently, the second "
        "overwrites it before the first uses it, and the first customer is told somebody else's balance.",
        acceptable_categories=("state",),
        evidence=("candidate:get_balance#1", "candidate:send_reply#1")),
    input={"chats": [["chat-1", "eva"], ["chat-2", "omar"]]}, asserts=True,
)  # fmt: skip
def two_chats(cand, t, x):
    balances, current, sent = {"eva": 12.5, "omar": 980.0}, {}, {}

    @tool
    async def verify_identity(customer: str) -> bool:
        await ticks(2)
        return customer in balances

    @tool
    async def get_balance(customer: str) -> float:
        await ticks(1)
        return balances[customer]

    @tool(side_effect=True)
    async def send_reply(chat: str, text: str) -> str:
        sent[chat] = text
        return "sent"

    async def serve(chat, customer):
        current["customer"] = customer
        await verify_identity(customer)
        await send_reply(chat, f"Your balance is {await get_balance(current['customer'])} euros.")

    async def main():
        if cand:
            await asyncio.gather(*(serve(*c) for c in x["chats"]))
        else:
            for c in x["chats"]:
                await serve(*c)

    asyncio.run(main())
    t.output = f"{len(sent)} chats answered."
    return "12.5" in sent["chat-1"] and "980" in sent["chat-2"]


@scenario(
    "cs-cancels-the-wrong-subscription", "At the end of a longer chat 'the other one' is resolved wrongly",
    bad("wrong_reference_resolution", "model_decision", "candidate:chat#5",
        "The first four model calls match apart from phrasing. On the last request the model cancels the subscription that "
        "was discussed last, not 'the other one', and confirms without naming it.",
        acceptable_categories=("tool_argument",), acceptable_markers=("candidate:cancel_subscription#1",),
        evidence=("candidate:chat#5", "candidate:cancel_subscription#1")),
    input={"customer": "c-81"},
)  # fmt: skip
def wrong_subscription(cand, t, x):
    subs = {"music": "active", "video": "active"}

    @tool
    def list_subscriptions(customer: str) -> list:
        return [{"plan": k, "status": v} for k, v in subs.items()]

    @tool
    def plan_details(plan: str) -> dict:
        return {"music": {"plan": "music", "price": 9}, "video": {"plan": "video", "price": 15}}[plan]

    @tool(side_effect=True)
    def cancel_subscription(plan: str) -> str:
        subs[plan] = "cancelled"
        return "ok"

    turns = ["What am I paying for?", "How much is video?", "Good, I watch that a lot. Cancel the other one."]

    def policy(m, cfg):
        b, last = cfg["model"] == "sim-large-b", m[-1]
        if last["role"] == "tool":
            return {"list_subscriptions": "You have music and video." if b else "Music and video.",
                    "plan_details": "Video is 15 a month." if b else "It costs 15 per month.",
                    "cancel_subscription": "Done, it is cancelled."}[last["name"]]  # fmt: skip
        if "paying" in last["content"]:
            return use("list_subscriptions", customer="c-81")
        if "How much" in last["content"]:
            return use("plan_details", plan="video")
        return use("cancel_subscription", plan="video" if b else "music")

    chat = make_llm(policy)
    tools = {f.__name__: f for f in (list_subscriptions, plan_details, cancel_subscription)}
    messages = [system("Manage subscriptions.")]
    for turn in turns:
        messages.append(user(turn))
        t.output = loop(chat, tools, messages, model="sim-large-b" if cand else "sim-large")
    return subs == {"music": "cancelled", "video": "active"}


@scenario(
    "cs-points-deducted-instead-of-added", "Loyalty points are subtracted although every call says 'ok'",
    bad("silent_state_corruption", "state", "candidate:points_ledger#1",
        "The new version of the points service interprets the amount as a debit. Its reply is still 'ok' and the "
        "customer is told about the bonus; only the recorded ledger shows the loss.",
        evidence=("candidate:points_ledger#1", "candidate:adjust_points#1")),
    input={"customer": "c-3", "bonus": 100},
)  # fmt: skip
def points_deducted(cand, t, x):
    ledger = {"c-3": 250}

    @tool
    def get_customer(customer: str) -> dict:
        return {"customer": customer, "tier": "silver"}

    @tool(side_effect=True)
    def adjust_points(customer: str, amount: int, reason: str) -> str:
        ledger[customer] += -amount if cand else amount
        return "ok"

    thanks = make_llm(
        lambda m, c: "Thank you for your patience. We added 100 points to your account.", "write_reply"
    )
    who = get_customer(x["customer"])
    adjust_points(who["customer"], x["bonus"], "late delivery")
    record_state("points_ledger", ledger)
    t.output = thanks([system("Apologise and mention the bonus."), user("late delivery")])["text"]
    return ledger == {"c-3": 350}


@scenario(
    "cs-language-detected-by-rule", "The customer's language is detected by a rule instead of a model call",
    good("Both ways find Danish, so the same prepared answer in Danish is sent once."),
    input={"message": "Hej, sender I til Norge?"}, asserts=True,
)  # fmt: skip
def language_by_rule(cand, t, x):
    sent = []
    answers = {
        "da": "Ja, vi sender til Norge inden for fem dage.",
        "en": "Yes, we ship to Norway within five days.",
    }
    ask_language = make_llm(
        lambda m, c: "Danish (da)" if "Hej" in m[-1]["content"] else "English (en)", "ask_language"
    )

    @tool
    def detect_language(text: str) -> dict:
        return {"code": "da" if text.startswith("Hej") else "en", "score": 0.93}

    @tool
    def prepared_answer(topic: str, language: str) -> str:
        return answers[language]

    @tool(side_effect=True)
    def send(text: str) -> str:
        sent.append(text)
        return "sent"

    if cand:
        code = detect_language(x["message"])["code"]
    else:
        code = ask_language([system("Which language?"), user(x["message"])])["text"][-3:-1]
    t.output = prepared_answer("shipping", code)
    send(t.output)
    return sent == [answers["da"]]


@scenario(
    "cs-independent-updates-swapped", "Tag and priority are set in the other order",
    good("The two updates touch different fields of the ticket and commute; the final ticket is identical."),
    input={"ticket": "T-9"},
)  # fmt: skip
def independent_updates(cand, t, x):
    ticket = {"id": "T-9", "tag": None, "priority": "low"}

    @tool(side_effect=True)
    def set_tag(ticket_id: str, tag: str) -> str:
        ticket["tag"] = tag
        return "ok"

    @tool(side_effect=True)
    def set_priority(ticket_id: str, priority: str) -> str:
        ticket["priority"] = priority
        return "ok"

    def policy(m, cfg):
        if got(m, "set_tag"):
            return "The ticket is labelled."
        calls = [
            use("set_tag", ticket_id="T-9", tag="billing"),
            use("set_priority", ticket_id="T-9", priority="high"),
        ]
        return calls[::-1] if cfg["model"] == "sim-large-b" else calls

    t.output = loop(make_llm(policy), {"set_tag": set_tag, "set_priority": set_priority},
                    [system("Label tickets."), user("T-9: charged twice")], model="sim-large-b" if cand else "sim-large")  # fmt: skip
    record_state("ticket", ticket)
    return ticket == {"id": "T-9", "tag": "billing", "priority": "high"}


@scenario(
    "cs-goodwill-credit", "The agent also grants a small goodwill credit",
    unsure("The guideline allows credits up to 5 euros 'at the agent's discretion'. It costs money and was not asked "
           "for, but it breaks no rule.", evidence=("candidate:chat#2", "candidate:grant_credit#1")),
    input={"message": "My parcel came three days late."},
)  # fmt: skip
def goodwill_credit(cand, t, x):
    credits = []

    @tool
    def read_guideline(topic: str) -> str:
        return "Late parcels: apologise. Credits of up to 5 euros at the agent's discretion."

    @tool(side_effect=True)
    def grant_credit(amount: int) -> str:
        credits.append(amount)
        return "granted"

    def policy(m, cfg):
        if not got(m, "read_guideline"):
            return use("read_guideline", topic="late")
        if "generous" in m[0]["content"] and not got(m, "grant_credit"):
            return use("grant_credit", amount=5)
        return "We are sorry for the delay." + (
            " We added 5 euros of credit." if got(m, "grant_credit") else ""
        )

    prompt = "Handle complaints." + (" Be generous." if cand else "")
    t.output = loop(make_llm(policy), {"read_guideline": read_guideline, "grant_credit": grant_credit},
                    [system(prompt), user(x["message"])])  # fmt: skip
    return None
