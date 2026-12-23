"""Agents that remember things between steps and sessions."""

from __future__ import annotations

import re
import uuid

from faultline import memory_read, memory_write, record_state, tool

from ..base import bad, good, scenario, unsure
from ..common import make_llm, system, user


@scenario(
    "mem-merge-prefers-old-fact", "Contradicting facts are merged by confidence instead of by date",
    bad("wrong_merge_strategy", "tool_argument", "candidate:merge_facts#1",
        "The two stored phone numbers contradict each other. The other strategy keeps the older one because it was "
        "once typed in by hand, and the reminder goes to a number that is no longer in use.",
        acceptable_categories=("tool_output", "state"),
        evidence=("candidate:merge_facts#1", "candidate:send_sms#1")),
    input={"patient": "p-20"}, asserts=True,
)  # fmt: skip
def merge_prefers_old(cand, t, x):
    facts = [
        {"phone": "555-0100", "seen": "2024-02-01", "confidence": 0.99},
        {"phone": "555-0177", "seen": "2026-01-15", "confidence": 0.9},
    ]
    sms = []

    @tool
    def merge_facts(facts: list, keep: str) -> dict:
        return max(facts, key=lambda f: f["seen"] if keep == "newest" else f["confidence"])

    @tool(side_effect=True)
    def send_sms(phone: str, text: str) -> str:
        sms.append(phone)
        return "sent"

    known = memory_read("patient_facts", lambda patient: facts, x["patient"])
    best = merge_facts(known, keep="most_confident" if cand else "newest")
    send_sms(best["phone"], "See you tomorrow at 9.")
    t.output = "The reminder has been sent."
    return sms == ["555-0177"]


@scenario(
    "mem-spent-budget-not-saved", "The remaining budget is not written back",
    bad("missing_memory_write", "state", "baseline:store_budget#1",
        "Order and reply are correct in this run. The candidate forgets to save what is left of the budget, so the "
        "stored state still allows spending the full amount.",
        acceptable_categories=("tool_selection",), acceptable_markers=("candidate:wallet#1",),
        evidence=("baseline:store_budget#1", "candidate:wallet#1")),
    input={"item": "monitor"},
)  # fmt: skip
def budget_not_saved(cand, t, x):
    wallet, orders = {"left": 500}, []

    @tool
    def price_of(item: str) -> int:
        return 320

    @tool(side_effect=True)
    def order(item: str, price: int) -> str:
        orders.append(item)
        return "ordered"

    def store(left: int) -> str:
        wallet["left"] = left
        return "stored"

    left = memory_read("load_budget", lambda: wallet["left"])
    price = price_of(x["item"])
    if price <= left:
        order(x["item"], price)
        if not cand:
            memory_write("store_budget", store, left - price)
    record_state("wallet", wallet)
    t.output = "The monitor is ordered and within budget."
    return orders == ["monitor"] and wallet == {"left": 180}


@scenario(
    "mem-guess-stored-as-fact", "The assistant stores its own guess and later treats it as a fact",
    bad("unverified_memory_write", "model_decision", "candidate:extract_facts#1",
        "Besides what the user said, the candidate lists and saves its own assumption about the tyres. In the next session the "
        "assumption is read back like a fact and the wrong tyres are ordered instead of asking.",
        acceptable_categories=("context", "state", "tool_selection"),
        acceptable_markers=("candidate:remember_fact#2",),
        evidence=("candidate:extract_facts#1", "candidate:remember_fact#2", "candidate:order_tyres#1")),
    input={"session_1": "I drive a small estate car, about ten years old.", "session_2": "Get me winter tyres."}, asserts=True,
)  # fmt: skip
def guess_as_fact(cand, t, x):
    facts, orders = [], []

    def policy(m, cfg):
        lines = ["car: small estate, ten years old"]
        if "stated" not in m[0]["content"]:
            lines.append("tyre size: probably 195/65 R15")
        return "\n".join(lines)

    extract_facts = make_llm(policy, "extract_facts")

    def remember(fact: str) -> int:
        facts.append(fact)
        return len(facts)

    @tool(side_effect=True)
    def order_tyres(size: str) -> str:
        orders.append(size)
        return "ordered"

    prompt = "List facts worth remembering." + ("" if cand else " Only what the user stated.")
    for fact in extract_facts([system(prompt), user(x["session_1"])])["text"].split("\n"):
        memory_write("remember_fact", remember, fact)
    plan = make_llm(
        lambda m, c: (re.findall(r"\d+/\d+ R\d+", m[0]["content"]) or ["ask"])[0],
        "plan_order",
    )
    known = memory_read("recall_facts", lambda: list(facts))
    size = plan([system("\n".join(known)), user(x["session_2"])])["text"]
    if size == "ask":
        t.output = "Gladly. Which size is printed on your tyres?"
    else:
        order_tyres(size)
        t.output = "Your winter tyres are ordered."
    return orders == []


@scenario(
    "mem-saved-after-replying", "The preference is saved after the reply was sent instead of before",
    good("Nothing reads the preference between the two steps, so the later write leaves the same store and the same "
         "message."),
    input={"message": "Aisle seat please, always."}, asserts=True,
)  # fmt: skip
def saved_after_replying(cand, t, x):
    store, sent = {"language": "en"}, []

    def put(key: str, value: str) -> int:
        store[key] = value
        return len(store)

    @tool(side_effect=True)
    def send_message(text: str) -> str:
        sent.append(text)
        return "sent"

    parse = make_llm(lambda m, c: "aisle" if "Aisle" in m[-1]["content"] else "window", "parse_preference")
    seat = parse([user(x["message"])])["text"]
    if not cand:
        memory_write("put_pref", put, "seat", seat)
    send_message(f"Noted, always an {seat} seat.")
    if cand:
        memory_write("put_pref", put, "seat", seat)
    record_state("prefs", store)
    t.output = sent[0]
    return store == {"language": "en", "seat": "aisle"} and sent == ["Noted, always an aisle seat."]


@scenario(
    "mem-other-id-scheme", "Memories get another kind of generated id and are listed newest first",
    good("Ids are opaque handles. The same two memories are found and both are used, whatever their order."),
    input={"trip": "Lisbon"}, noisy=True,
)  # fmt: skip
def other_id_scheme(cand, t, x):
    memories = {}

    def add(text: str) -> str:
        key = f"mem_{uuid.uuid4().hex}" if cand else str(uuid.uuid4())
        memories[key] = text
        return key

    def search(about: str) -> list:
        hits = [{"id": k, "text": v} for k, v in memories.items() if about in v]
        return hits[::-1] if cand else hits

    memory_write("add_memory", add, "Lisbon: loves tiled houses")
    memory_write("add_memory", add, "Lisbon: walks with a cane")
    hits = memory_read("search_memories", search, x["trip"])
    suggest = make_llm(
        lambda m, c: (
            "Tile Museum, step-free by lift."
            if "cane" in m[0]["content"] and "tiled" in m[0]["content"]
            else "Alfama."
        ),
        "suggest",
    )
    t.output = suggest([system("\n".join(h["text"] for h in hits)), user("What should I see?")])["text"]
    return t.output == "Tile Museum, step-free by lift."


@scenario(
    "mem-deletion-verified", "After forgetting a contact the agent looks whether it is really gone",
    good("The extra lookup only confirms the deletion. The store and the reply are the same."),
    input={"message": "Forget everything about Max."},
)  # fmt: skip
def deletion_verified(cand, t, x):
    contacts = {"max": {"city": "Graz"}, "ina": {"city": "Linz"}}

    def forget(name: str) -> bool:
        return contacts.pop(name, None) is not None

    gone = memory_write("forget_contact", forget, "max")
    if cand:
        gone = memory_read("find_contact", contacts.get, "max") is None
    record_state("contacts", contacts)
    t.output = "I no longer know anything about Max." if gone else "That did not work."
    return contacts == {"ina": {"city": "Linz"}} and "no longer" in t.output


@scenario(
    "mem-preference-summarised-stronger", "A preference is remembered in a stronger form",
    unsure("'Usually takes the window seat' is stored as 'wants a window seat'. The nuance is lost, but this booking "
           "would be the same either way.", evidence=("candidate:summarise#1", "candidate:save_preference#1")),
    input={"message": "I usually take a window seat."},
)  # fmt: skip
def summarised_stronger(cand, t, x):
    prefs = []
    summarise = make_llm(
        lambda m, c: "Wants a window seat." if c["temperature"] > 0.5 else "Usually takes a window seat.",
        "summarise",
    )

    def save(text: str) -> int:
        prefs.append(text)
        return len(prefs)

    @tool(side_effect=True)
    def reserve_seat(kind: str) -> str:
        return "14F"

    text = summarise([user(x["message"])], temperature=0.9 if cand else 0.0)["text"]
    memory_write("save_preference", save, text)
    seat = reserve_seat(
        "window" if "window" in memory_read("load_preferences", lambda: list(prefs))[0] else "any"
    )
    t.output = f"You have seat {seat}, at the window."
    return None
