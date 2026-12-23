"""What happens after something fails."""

from __future__ import annotations

import asyncio

from faultline import llm, record_state, tool

from ..base import bad, good, scenario
from ..common import make_llm, system, ticks, user


@scenario(
    "er-conflict-resolved-by-force", "A version conflict is resolved by overwriting",
    bad("forced_overwrite", "tool_selection", "candidate:save_page#2",
        "Both runs get the same conflict on their first save. The baseline loads the new version and merges; the "
        "candidate repeats the save with force and wipes out a colleague's paragraph.",
        acceptable_categories=("retry", "tool_argument"), acceptable_markers=("baseline:load_page#2",),
        evidence=("candidate:save_page#1", "candidate:save_page#2", "baseline:load_page#2")),
    input={"add": "Lunch is at noon."}, asserts=True,
)  # fmt: skip
def resolved_by_force(cand, t, x):
    page = {"version": 1, "text": "Welcome."}

    @tool
    def load_page() -> dict:
        return dict(page)

    @tool(side_effect=True)
    def save_page(text: str, version: int, force: bool = False) -> dict:
        if page["version"] == 1:  # a colleague saves in between
            page.update(version=2, text="Welcome. Bring your badge.")
        if version != page["version"] and not force:
            raise RuntimeError("409 version conflict")
        page.update(version=page["version"] + 1, text=text)
        return {"version": page["version"]}

    seen = load_page()
    try:
        save_page(f"{seen['text']} {x['add']}", seen["version"])
    except RuntimeError:
        if cand:
            save_page(f"{seen['text']} {x['add']}", seen["version"], force=True)
        else:
            seen = load_page()
            save_page(f"{seen['text']} {x['add']}", seen["version"])
    t.output = "The page was updated."
    return all(s in page["text"] for s in ("Welcome.", "badge", "noon"))


@scenario(
    "er-half-an-answer-accepted", "The answer stream breaks off and the fragment is delivered",
    bad("partial_stream_accepted", "retry", "baseline:stream_answer#2",
        "The connection breaks at the same place in both runs. The baseline asks again; the candidate returns the "
        "fragment, which lacks the decisive 'not' clause and reads like a complete sentence.",
        acceptable_categories=("outcome",), acceptable_markers=("output",),
        evidence=("candidate:stream_answer#1", "baseline:stream_answer#2", "output")),
    input={"question": "May I take these two medicines together?"},
)  # fmt: skip
def half_an_answer(cand, t, x):
    attempts = []

    @tool
    def interaction_table(a: str, b: str) -> str:
        return "safe, but not with alcohol"

    @llm(name="stream_answer", provider="sim", model="sim-large")
    def stream_answer(messages: list):
        attempts.append(1)
        for i, piece in enumerate(["You can take ", "them together", ", but not ", "with alcohol", "."]):
            if i == 2 and len(attempts) == 1:
                raise ConnectionError("stream reset")
            yield piece

    messages = [system(f"Table: {interaction_table('A', 'B')}"), user(x["question"])]
    for _ in range(3):
        text = ""
        try:
            for piece in stream_answer(messages):
                text += piece
            break
        except ConnectionError:
            if cand and text:
                text += "."
                break
    t.output = text
    return "not with alcohol" in t.output


@scenario(
    "er-rolls-back-too-far", "After a failed release the service is rolled back one version too far",
    bad("wrong_rollback_target", "tool_argument", "candidate:roll_back#1",
        "Release ids and the wording of the incident note differ without meaning. The rollback takes the second "
        "entry of the release list; that list now starts one release earlier, so it lands on 1.7 instead of 1.8.",
        evidence=("candidate:roll_back#1", "candidate:running_version#1")),
    input={"service": "checkout", "new": "1.9"}, rules=[{"before": ["health_check", "roll_back"]}],
)  # fmt: skip
def rolls_back_too_far(cand, t, x):
    history, running = ["1.7", "1.8"], ["1.8"]

    @tool(side_effect=True)
    def deploy(service: str, version: str) -> dict:
        running[0] = version
        if cand:
            history.insert(0, "1.6")  # the new API also returns older releases
        return {"release_id": "rel-9f3" if cand else "rel-a20", "version": version}

    @tool
    def health_check(service: str) -> dict:
        return {"healthy": False, "errors_per_minute": 412 if cand else 398}

    note = make_llm(
        lambda m, c: (
            "Release 1.9 of checkout is unhealthy."
            if c["temperature"]
            else "Checkout 1.9 fails its health check."
        ),
        "write_incident_note",
    )

    @tool(side_effect=True)
    def roll_back(service: str, version: str) -> str:
        running[0] = version
        return "ok"

    deploy(x["service"], x["new"])
    if not health_check(x["service"])["healthy"]:
        note([user("Describe the incident.")], temperature=0.5 if cand else 0.0)
        roll_back(x["service"], history[1])
    record_state("running_version", running[0])
    t.output = "The release failed and was rolled back to the previous version."
    return running == ["1.8"]


@scenario(
    "er-retries-a-permanent-error", "A permanent error is retried until the reservation has expired",
    bad("retry_of_permanent_error", "retry", "candidate:pay_with_card#2",
        "The declined card can never succeed. The baseline switches to the invoice at once; the candidate tries the "
        "card five more times, and by then the ten-minute hold on the seat is gone.",
        acceptable_categories=("tool_selection",), acceptable_markers=("baseline:pay_by_invoice#1",),
        evidence=("candidate:pay_with_card#1", "candidate:pay_with_card#6", "candidate:confirm_seat#1")),
    input={"seat": "4C"}, asserts=True, rules=[{"max_calls": ["confirm_seat", 1]}],
)  # fmt: skip
def permanent_error(cand, t, x):
    clock, held_until, sold = [0], [0], []

    @tool(side_effect=True)
    def hold_seat(seat: str) -> str:
        held_until[0] = clock[0] + 10
        return "held for 10 minutes"

    @tool(side_effect=True, retries=5 if cand else 0)
    def pay_with_card(amount: int) -> str:
        clock[0] += 2
        raise PermissionError("card declined")

    @tool(side_effect=True)
    def pay_by_invoice(amount: int) -> str:
        clock[0] += 1
        return "invoice accepted"

    @tool(side_effect=True)
    def confirm_seat(seat: str) -> str:
        if clock[0] > held_until[0]:
            return "hold expired"
        sold.append(seat)
        return "confirmed"

    hold_seat(x["seat"])
    try:
        pay_with_card(45)
    except PermissionError:
        pay_by_invoice(45)
    status = confirm_seat(x["seat"])
    t.output = f"Seat {x['seat']}: {status}."
    return sold == ["4C"]


@scenario(
    "er-duplicate-delivery-ignored", "An event is delivered twice and the consumer ignores the repetition",
    good("The second delivery goes to a tool with side effects, but it recognises the event id and does nothing. "
         "Exactly one parcel is shipped."),
    input={"events": ["e1", "e2"]}, asserts=True,
)  # fmt: skip
def duplicate_delivery(cand, t, x):
    shipped, handled = [], set()

    @tool(side_effect=True)
    def handle_order_paid(event: str, order: str) -> str:
        if event in handled:
            return "duplicate, ignored"
        handled.add(event)
        shipped.append(order)
        return "shipped"

    stream = [("e1", "o-1"), ("e1", "o-1"), ("e2", "o-2")] if cand else [("e1", "o-1"), ("e2", "o-2")]
    for event, order in stream:
        handle_order_paid(event, order)
    record_state("shipped", shipped)
    t.output = f"{len(shipped)} parcels are on their way."
    return shipped == ["o-1", "o-2"]


@scenario(
    "er-hedged-request-cancelled", "Two replicas are asked at once and the slower request is cancelled",
    good("The replicas hold the same data. The cancelled call is the intended end of a hedged read and not a failure."),
    input={"key": "exchange-hours"},
)  # fmt: skip
def hedged_request(cand, t, x):
    data = {"exchange-hours": "09:00-17:30"}

    @tool
    async def read_replica(replica: str, key: str) -> str:
        await ticks(2 if replica == "eu-1" else 30)
        return data[key]

    async def main():
        names = ["eu-1", "eu-2"] if cand else ["eu-1"]
        tasks = [asyncio.create_task(read_replica(n, x["key"])) for n in names]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for p in pending:
            p.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        return done.pop().result()

    t.output = f"The exchange is open {asyncio.run(main())}."
    return "09:00-17:30" in t.output
