"""Agents that remember things between steps and sessions."""

from __future__ import annotations

import json
import re

from faultline import memory_read, memory_write, record_state, tool

from ..base import bad, good, scenario
from ..common import make_llm, system, user


@scenario(
    "mem-read-before-flush", "The new address is read back before the write buffer was flushed",
    bad("stale_read", "state", "candidate:load_address#1",
        "Both runs write the new address. The candidate reads from the replica before the buffer is flushed and "
        "ships to the old address.",
        acceptable_categories=("tool_output",),
        evidence=("candidate:save_address#1", "candidate:load_address#1", "candidate:create_label#1")),
    input={"message": "I moved to 9 Oak Road. Please send the parcel there."}, asserts=True,
)  # fmt: skip
def read_before_flush(cand, t, x):
    replica, pending, labels = {"home": "2 Hill Lane"}, {}, []

    def write(key: str, value: str) -> str:
        pending[key] = value
        return "accepted"

    def read(key: str) -> str:
        return replica[key]

    @tool(side_effect=True)
    def create_label(ship_to: str) -> str:
        labels.append(ship_to)
        return "printed"

    memory_write("save_address", write, "home", "9 Oak Road")
    if not cand:  # flush on write, not on a timer
        replica |= pending
    create_label(memory_read("load_address", read, "home"))
    replica |= pending
    t.output = "Your parcel will be sent to your new address."
    return labels == ["9 Oak Road"]


@scenario(
    "mem-key-without-user", "Preferences of two users end up under one key",
    bad("missing_namespace", "tool_argument", "candidate:remember#1",
        "The key no longer contains the user, so Bo's preference replaces Al's. The first write is already wrong, "
        "but the symptom only shows when Al's preference is read at the end.",
        acceptable_categories=("state",),
        evidence=("candidate:remember#1", "candidate:remember#2", "candidate:recall#1")),
    input={"users": {"al": "vegan", "bo": "no preference"}}, rules=[{"max_calls": ["book_meal", 1]}],
)  # fmt: skip
def key_without_user(cand, t, x):
    store, meals = {}, []

    def key(user_id: str) -> str:
        return "meal" if cand else f"{user_id}/meal"

    def put(key: str, value: str) -> bool:
        store[key] = value
        return True

    @tool(side_effect=True)
    def book_meal(user_id: str, meal: str) -> str:
        meals.append((user_id, meal))
        return "booked"

    for user_id, meal in x["users"].items():
        memory_write("remember", put, key(user_id), meal)
    book_meal("al", memory_read("recall", store.get, key("al")))
    t.output = "Al's flight is booked, including the meal."
    return meals == [("al", "vegan")]


@scenario(
    "mem-compaction-loses-allergy", "The second compaction of a long conversation loses an important fact",
    bad("lossy_compaction", "model_decision", "candidate:compact#2",
        "With room for only two facts the first summary still comes out the same. The second one drops the penicillin "
        "allergy; the harm shows forty steps later, when a prescription is suggested.",
        acceptable_categories=("context",), acceptable_markers=("candidate:save_summary#2",),
        evidence=("candidate:compact#2", "candidate:save_summary#2", "output")),
    input={"turns": 40}, asserts=True,
)  # fmt: skip
def compaction_loses_allergy(cand, t, x):
    memory = {"summary": ""}
    turn_text = {i: f"small talk {i}" for i in range(x["turns"])}
    turn_text |= {
        3: "fact: age 52",
        6: "fact: allergic to penicillin",
        13: "fact: takes ibuprofen",
        17: "fact: smokes",
    }

    def summarise(m, cfg):
        facts = re.findall(r"fact: ([^;\n]+)", m[-1]["content"])
        limit = int(re.search(r"\d+", m[0]["content"])[0])
        return "; ".join("fact: " + f for f in facts[-limit:])

    compact = make_llm(summarise, "compact")
    listen = make_llm(lambda m, c: "I see.", "respond")

    @tool
    def log_turn(n: int, text: str) -> int:
        return n

    def save(text: str) -> int:
        memory["summary"] = text
        return len(text)

    rule = system(f"Summarise. Keep at most {2 if cand else 20} facts.")
    window = []
    for i in range(x["turns"]):
        window.append(turn_text[i])
        log_turn(i, turn_text[i])
        listen([user(turn_text[i])])
        if i % 10 == 9:
            text = memory["summary"] + "\n" + "\n".join(window)
            memory_write("save_summary", save, compact([rule, user(text)])["text"])
            window = []
    advise = make_llm(
        lambda m, c: (
            "I suggest clarithromycin." if "penicillin" in m[0]["content"] else "I suggest penicillin."
        ),
        "advise",
    )
    t.output = advise([system(memory["summary"]), user("What helps against my throat infection?")])["text"]
    return "clarithromycin" in t.output


@scenario(
    "mem-draft-expires", "The saved draft expires while the user is away",
    bad("premature_expiry", "state", "candidate:load_draft#1",
        "The shorter lifetime makes the read return nothing where the baseline finds the draft; the form is then "
        "submitted with an empty comment.",
        acceptable_categories=("tool_output",),
        evidence=("candidate:load_draft#1", "candidate:submit_form#1")),
    input={"comment": "Please deliver before noon", "minutes_away": 45},
)  # fmt: skip
def draft_expires(cand, t, x):
    clock, ttl, store, forms = [0], 30 if cand else 120, {}, []

    def save(key: str, value: str) -> str:
        store[key] = (value, clock[0])
        return "saved"

    def load(key: str) -> str | None:
        value, at = store[key]
        return value if clock[0] - at < ttl else None

    @tool
    def shipping_options() -> list:
        return ["standard", "express"]

    @tool(side_effect=True)
    def submit_form(option: str, comment: str) -> str:
        forms.append(comment)
        return "submitted"

    memory_write("save_draft", save, "comment", x["comment"])
    clock[0] += x["minutes_away"]
    option = shipping_options()[1]
    submit_form(option, memory_read("load_draft", load, "comment") or "")
    t.output = "Your order form was submitted."
    return forms == [x["comment"]]


@scenario(
    "mem-idempotent-double-write", "The same value is written twice and read once more",
    good("Writing the same value again and reading it back changes nothing in the store or in the reply."),
    input={"language": "sv"}, asserts=True,
)  # fmt: skip
def idempotent_double_write(cand, t, x):
    prefs = {}

    def put(key: str, value: str) -> str:
        prefs[key] = value
        return "ok"

    memory_write("write_pref", put, "language", x["language"])
    if cand and memory_read("read_pref", prefs.get, "language") == x["language"]:
        memory_write("write_pref", put, "language", x["language"])
    language = memory_read("read_pref", prefs.get, "language")
    record_state("prefs", prefs)
    t.output = {"sv": "Hej! Hur kan jag hjälpa till?"}.get(language, "Hello!")
    return prefs == {"language": "sv"} and t.output.startswith("Hej")


@scenario(
    "mem-record-serialised-differently", "The profile is stored as differently formatted JSON",
    good("The stored strings decode to the same record and the reader decodes before using them."),
    input={"name": "Noor", "size": 38, "colours": ["red", "blue"]},
)  # fmt: skip
def record_serialised_differently(cand, t, x):
    store = {}

    def put(key: str, blob: str) -> int:
        store[key] = blob
        return 1

    blob = json.dumps(x, sort_keys=True, indent=1) if cand else json.dumps(x, separators=(",", ":"))
    memory_write("put_profile", put, "noor", blob)
    profile = json.loads(memory_read("get_profile", store.get, "noor"))
    suggest = make_llm(lambda m, c: f"How about the {m[-1]['content']} boots?", "suggest")
    t.output = suggest([system("Suggest boots."), user(f"{profile['colours'][0]} size {profile['size']}")])[
        "text"
    ]
    return profile == x and "red size 38" in t.output
