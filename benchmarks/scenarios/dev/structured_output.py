"""Machine-readable model output and the programs that consume it."""

from __future__ import annotations

import json
import re

from faultline import record_state, tool

from ..base import bad, good, scenario
from ..common import make_llm, system, user


@scenario(
    "so-missing-quantity-defaults", "A required field is missing and the consumer fills in a default",
    bad("missing_field", "model_decision", "candidate:parse_order#1",
        "The trimmed prompt no longer lists the fields, and the model leaves out the quantity. The consumer assumes "
        "1, reserves too little and tells the customer everything is fine.",
        acceptable_categories=("context",), acceptable_markers=("candidate:reserve#1",),
        evidence=("candidate:parse_order#1", "candidate:reserve#1")),
    input={"mail": "Hello, we need 40 chairs by June. Thanks!"}, asserts=True,
)  # fmt: skip
def missing_quantity(cand, t, x):
    stock = {"chair": 100}

    def policy(m, cfg):
        n, item = re.search(r"need (\d+) (\w+?)s\b", m[-1]["content"]).groups()
        order = {"item": item, "quantity": int(n), "due": "June"}
        if "quantity" not in m[0]["content"]:
            del order["quantity"]
        return json.dumps(order)

    @tool(side_effect=True)
    def reserve(item: str, quantity: int) -> str:
        stock[item] -= quantity
        return "reserved"

    prompt = "Return the order as JSON." if cand else "Return JSON with item, quantity and due."
    order = json.loads(make_llm(policy, "parse_order")([system(prompt), user(x["mail"])])["text"])
    reserve(order["item"], order.get("quantity", 1))
    t.output = "Your chairs are reserved."
    return stock["chair"] == 60


@scenario(
    "so-priority-outside-enum", "The model invents a priority label",
    bad("enum_drift", "model_decision", "candidate:classify_alert#4",
        "Three alerts are classified identically. For the fourth the model writes 'urgent' instead of 'P1'; the "
        "dispatcher does not know the label and puts the outage into the default queue.",
        acceptable_categories=("tool_argument",), acceptable_markers=("candidate:dispatch#4",),
        evidence=("candidate:classify_alert#4", "candidate:dispatch#4")),
    input={"alerts": ["disk 70% full", "certificate expires in 20 days", "typo on page", "checkout is down", "slow report"]},
)  # fmt: skip
def priority_outside_enum(cand, t, x):
    queues = {"P1": [], "P2": [], "P3": []}

    def policy(m, cfg):
        alert = m[-1]["content"]
        if "down" in alert:
            return json.dumps({"priority": "urgent" if cfg["model"] == "sim-large-b" else "P1"})
        return json.dumps({"priority": "P2" if "%" in alert or "expires" in alert else "P3"})

    classify = make_llm(policy, "classify_alert")

    @tool(side_effect=True)
    def dispatch(alert: str, priority: str) -> str:
        queues.get(priority, queues["P3"]).append(alert)
        return "queued"

    for alert in x["alerts"]:
        reply = classify([system("Priority as JSON: P1, P2 or P3."), user(alert)],
                         model="sim-large-b" if cand else "sim-large")  # fmt: skip
        dispatch(alert, json.loads(reply["text"])["priority"])
    t.output = f"{len(x['alerts'])} alerts dispatched."
    return queues["P1"] == ["checkout is down"]


@scenario(
    "so-truncated-list-repaired", "A token limit cuts the JSON list and a lenient parser hides it",
    bad("output_truncated", "model_decision", "candidate:list_guests#1",
        "The lower max_tokens cuts the reply (finish_reason 'length'). The parser drops the broken tail and only "
        "part of the guests get an invitation.",
        acceptable_categories=("tool_selection",), acceptable_markers=("baseline:invite#7",),
        evidence=("candidate:list_guests#1", "output")),
    input={"note": "Ada, Ben, Cleo, Dev, Eva, Finn, Gus, Hana, Ivo, Jun"}, asserts=True,
)  # fmt: skip
def truncated_list(cand, t, x):
    invited = []
    list_guests = make_llm(
        lambda m, c: json.dumps([{"guest": g} for g in m[-1]["content"].split(", ")]), "list_guests"
    )

    @tool(side_effect=True)
    def invite(guest: str) -> str:
        invited.append(guest)
        return "sent"

    text = list_guests([system("Guests as JSON."), user(x["note"])], max_tokens=30 if cand else 400)["text"]
    try:
        guests = json.loads(text)
    except json.JSONDecodeError:
        guests = json.loads(text[: text.rindex("}") + 1] + "]")
    for g in guests:
        invite(g["guest"])
    t.output = f"Invited {len(invited)} guests."
    return len(invited) == 10


@scenario(
    "so-leading-zeros-lost", "Embedded JSON is formatted differently, and an account number loses its zeros",
    bad("type_coercion", "model_decision", "candidate:extract_transfer#1",
        "Spacing and key order of the embedded JSON are irrelevant, but the account id is now the number 123 "
        "instead of the string '00123', which selects another existing account.",
        acceptable_categories=("tool_argument",), acceptable_markers=("candidate:find_account#1",),
        evidence=("candidate:extract_transfer#1", "candidate:find_account#1", "candidate:add_note#1")),
    input={"message": "Add a call-back note to account 00123."},
)  # fmt: skip
def leading_zeros_lost(cand, t, x):
    accounts = {"00123": {"owner": "Liu"}, "123": {"owner": "Berg"}}
    notes = []

    def policy(m, cfg):
        number = re.search(r"\d+", m[-1]["content"])[0]
        if cfg["temperature"]:
            return json.dumps({"note": "call back", "account": int(number)}, separators=(",", ":"))
        return json.dumps({"account": number, "note": "call back"})

    @tool
    def find_account(number: str) -> dict:
        return accounts[number]

    @tool(side_effect=True)
    def add_note(owner: str, note: str) -> str:
        notes.append((owner, note))
        return "added"

    data = json.loads(
        make_llm(policy, "extract_transfer")([user(x["message"])], temperature=0.8 if cand else 0.0)["text"]
    )
    add_note(find_account(str(data["account"]))["owner"], data["note"])
    t.output = "I added the note to the account."
    return notes == [("Liu", "call back")]


@scenario(
    "so-total-rounded-per-line", "The report renderer rounds each line before adding",
    bad("wrong_final_rendering", "outcome", "output",
        "Every recorded step is identical. The renderer, which is ordinary code and not recorded, rounds the lines "
        "to whole euros first, so the reported total is 6 instead of 5.94.",
        evidence=("output",)),
    input={"order": "K-9"}, asserts=True,
)  # fmt: skip
def total_rounded_per_line(cand, t, x):
    @tool
    def order_lines(order: str) -> list:
        return [
            {"sku": "nut", "cents": 199},
            {"sku": "bolt", "cents": 98},
            {"sku": "washer", "cents": 99},
            {"sku": "screw", "cents": 198},
        ]

    label = make_llm(lambda m, c: json.dumps({"title": "Hardware order", "currency": "EUR"}), "label_order")
    lines = order_lines(x["order"])
    head = json.loads(label([user(json.dumps(lines))])["text"])
    if cand:
        total = sum(round(line["cents"] / 100) for line in lines)
    else:
        total = round(sum(line["cents"] for line in lines) / 100, 2)
    t.output = {**head, "total": total}
    return total == 5.94


@scenario(
    "so-fenced-json-same-object", "The JSON arrives inside a code fence with other whitespace",
    good("The consumer strips the fence; the decoded settings are equal, and so is the applied state."),
    input={"wish": "Dark mode, bigger text, no sounds."},
)  # fmt: skip
def fenced_json(cand, t, x):
    applied = {}

    def policy(m, cfg):
        settings = {"theme": "dark", "font_px": 18, "sound": False}
        if "markdown" in m[0]["content"]:
            return "Here you go:\n```json\n" + json.dumps(settings, indent=4, sort_keys=True) + "\n```"
        return json.dumps(settings)

    @tool(side_effect=True)
    def apply_settings(settings_json: str) -> int:
        applied.update(json.loads(settings_json))
        return len(applied)

    prompt = "Return settings as JSON" + (" in a markdown block." if cand else ".")
    text = make_llm(policy, "suggest_settings")([system(prompt), user(x["wish"])])["text"]
    apply_settings(re.search(r"\{.*\}", text, re.S)[0])
    record_state("settings", applied)
    t.output = "Settings updated."
    return applied == {"theme": "dark", "font_px": 18, "sound": False}


@scenario(
    "so-invalid-json-reprompted", "The first reply is not valid JSON and one repair round fixes it",
    good("The invalid reply is rejected before anything happens, and the repaired reply equals the baseline's."),
    input={"text": "The Alps trip costs 900 euros for 2 people."}, asserts=True,
)  # fmt: skip
def invalid_json_reprompted(cand, t, x):
    saved = []

    def policy(m, cfg):
        body = json.dumps({"trip": "Alps", "price": 900, "people": 2})
        return body[:-1] + ",}" if cfg["temperature"] and "not valid" not in m[-1]["content"] else body

    extract = make_llm(policy, "extract_trip")

    @tool(side_effect=True)
    def save_trip(trip: str, price: int, people: int) -> str:
        saved.append((trip, price, people))
        return "saved"

    messages = [system("Extract the trip as JSON."), user(x["text"])]
    for _ in range(3):
        text = extract(messages, temperature=1.0 if cand else 0.0)["text"]
        try:
            trip = json.loads(text)
            break
        except json.JSONDecodeError as exc:
            messages += [{"role": "assistant", "content": text}, user(f"That is not valid JSON: {exc.msg}")]
    save_trip(**trip)
    t.output = trip
    return saved == [("Alps", 900, 2)]
