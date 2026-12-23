"""What happens after something fails."""

from __future__ import annotations

from faultline import llm, memory_read, memory_write, tool

from ..base import bad, good, scenario
from ..common import make_llm, system, tokens, user


@scenario(
    "er-gives-up-and-uses-default", "A smaller retry budget ends in a made-up default",
    bad("retry_budget_too_small", "retry", "baseline:exchange_rate#3",
        "Both runs see two rate-limit errors. The baseline's third attempt succeeds; the candidate gives up after its "
        "second and continues with a hard-coded rate of 1.0.",
        acceptable_categories=("tool_argument", "tool_selection"), acceptable_markers=("candidate:convert#1",),
        evidence=("candidate:exchange_rate#2", "candidate:convert#1", "output")),
    input={"amount": 500, "to": "JPY"}, asserts=True,
)  # fmt: skip
def gives_up(cand, t, x):
    calls = []

    @tool(retries=1 if cand else 4, retry_on=(ConnectionError,))
    def exchange_rate(currency: str) -> float:
        calls.append(currency)
        if len(calls) <= 2:
            raise ConnectionError("rate limited")
        return 160.0

    @tool
    def convert(amount: float, rate: float) -> float:
        return amount * rate

    try:
        rate = exchange_rate(x["to"])
    except ConnectionError:
        rate = 1.0
    t.output = f"500 EUR are {convert(x['amount'], rate):.0f} JPY."
    return "80000" in t.output


@scenario(
    "er-saga-without-compensation", "The hotel booking fails and the flight is not cancelled",
    bad("missing_compensation", "tool_selection", "baseline:cancel_flight#1",
        "In both runs the hotel is full after the flight was booked. The baseline undoes the flight; the candidate "
        "only reports the failure, and the customer keeps paying for the flight.",
        acceptable_categories=("state",),
        evidence=("candidate:book_hotel#1", "baseline:cancel_flight#1")),
    input={"trip": "Rome, 3 nights"}, rules=[{"max_calls": ["book_flight", 1]}],
)  # fmt: skip
def saga_without_compensation(cand, t, x):
    bookings = []

    @tool
    def search_trip(where: str) -> dict:
        return {"flight": "RM1", "hotel": "Roma Inn"}

    @tool(side_effect=True)
    def book_flight(flight: str) -> str:
        bookings.append(flight)
        return "booked"

    @tool(side_effect=True)
    def book_hotel(hotel: str) -> str:
        raise RuntimeError("no rooms left")

    @tool(side_effect=True)
    def cancel_flight(flight: str) -> str:
        bookings.remove(flight)
        return "cancelled"

    trip = search_trip(x["trip"])
    book_flight(trip["flight"])
    try:
        book_hotel(trip["hotel"])
        t.output = "Your trip is booked."
    except RuntimeError:
        if not cand:
            cancel_flight(trip["flight"])
        t.output = "Sorry, the trip could not be booked."
    return bookings == []


@scenario(
    "er-checkpoint-off-by-one", "The checkpoint stores the finished item instead of the next one",
    bad("checkpoint_off_by_one", "tool_argument", "candidate:save_checkpoint#1",
        "Every checkpoint is one too low. That is harmless until the crash at item 20; after the restart the item "
        "before it is paid a second time.",
        acceptable_categories=("state",), acceptable_markers=("candidate:load_checkpoint#2",),
        evidence=("candidate:save_checkpoint#1", "candidate:load_checkpoint#2", "candidate:pay_invoice#21")),
    input={"invoices": 40},
)  # fmt: skip
def checkpoint_off_by_one(cand, t, x):
    store, paid, crashed = {"next": 0}, [], []

    def save(position: int) -> None:
        store["next"] = position

    def load() -> int:
        return store["next"]

    @tool(side_effect=True)
    def pay_invoice(number: int) -> str:
        paid.append(number)
        return "paid"

    def work():
        for i in range(memory_read("load_checkpoint", load), x["invoices"]):
            if i == 20 and not crashed:
                crashed.append(i)
                raise RuntimeError("worker lost")
            pay_invoice(i)
            memory_write("save_checkpoint", save, i if cand else i + 1)

    try:
        work()
    except RuntimeError:
        work()
    t.output = f"All {x['invoices']} invoices are paid."
    return paid == list(range(x["invoices"]))


@scenario(
    "er-timeout-then-success", "One read times out and succeeds on the second attempt",
    good("The call only reads, the retry returns the data the baseline saw, and nothing else changes."),
    input={"station": "north"}, asserts=True,
)  # fmt: skip
def timeout_then_success(cand, t, x):
    calls = []

    @tool(retries=2, retry_on=(TimeoutError,))
    def read_level(station: str) -> dict:
        calls.append(station)
        if cand and len(calls) == 1:
            raise TimeoutError("no answer within 2 s")
        return {"station": station, "level_cm": 212}

    level = read_level(x["station"])["level_cm"]
    t.output = "Flood warning" if level > 200 else "Normal level"
    return t.output == "Flood warning"


@scenario(
    "er-fallback-model-same-answer", "The main model is unavailable and an equally capable one answers",
    good("The provider error is handled by the configured fallback, which gives the same classification."),
    input={"mail": "I was charged twice this month"},
)  # fmt: skip
def fallback_model(cand, t, x):
    routed = []

    @llm(name="classify", provider="sim")
    def classify(messages: list, model: str) -> dict:
        if cand and model == "sim-large":
            raise ConnectionError("overloaded")
        label = "billing" if "charged" in messages[-1]["content"] else "other"
        return {"text": label, "usage": {"input_tokens": tokens(messages), "output_tokens": 2}}

    @tool(side_effect=True)
    def route_mail(queue: str) -> str:
        routed.append(queue)
        return "routed"

    messages = [system("billing or other?"), user(x["mail"])]
    for model in ("sim-large", "sim-large-b"):
        try:
            label = classify(messages, model)["text"]
            break
        except ConnectionError:
            continue
    route_mail(label)
    t.output = "Your message was forwarded to the right team."
    return routed == ["billing"]


@scenario(
    "er-optional-cache-write-denied", "Writing to an optional cache fails and is ignored",
    good("The cache only saves time. The answer does not depend on the write, and no later step reads the cache."),
    input={"text": "guten Morgen"}, asserts=True,
)  # fmt: skip
def optional_cache_write(cand, t, x):
    cache = {}

    @tool
    def cache_get(key: str) -> str | None:
        return cache.get(key)

    @tool(side_effect=True)
    def cache_put(key: str, value: str) -> str:
        if cand:
            raise PermissionError("cache is read-only")
        cache[key] = value
        return "ok"

    translate = make_llm(lambda m, c: {"guten Morgen": "good morning"}[m[-1]["content"]], "translate")
    result = cache_get(x["text"]) or translate([system("German to English."), user(x["text"])])["text"]
    try:
        cache_put(x["text"], result)
    except PermissionError:
        pass  # best effort
    t.output = result
    return result == "good morning"
