"""Several agents that hand work to each other."""

from __future__ import annotations

import asyncio

from faultline import agent, handoff, record_state, tool

from ..base import bad, good, scenario, unsure
from ..common import make_llm, system, ticks, user


@scenario(
    "ma-handoff-drops-allergy", "The planner's handoff no longer mentions the allergy",
    bad("handoff_drops_constraint", "context", "candidate:planner -> cook#1",
        "The planner knew about the nut allergy, but the slimmed-down payload omits it. The cook then picks a dish "
        "with almonds, which is a reasonable choice given what it was told.",
        acceptable_markers=("candidate:choose_dish#1",),
        evidence=("candidate:planner -> cook#1", "candidate:order_dish#1")),
    input={"request": "Dinner for four on Friday. One guest is allergic to nuts."}, asserts=True,
)  # fmt: skip
def handoff_drops_allergy(cand, t, x):
    menu = {"almond trout": ["trout", "almond"], "mushroom risotto": ["rice", "mushroom"]}
    orders = []

    understand = make_llm(lambda m, c: "guests=4; day=Friday; avoid=almond,walnut", "understand_request")

    def pick(m, cfg):
        brief = m[-1]["content"]
        return next(d for d, parts in menu.items() if not any(p in brief for p in parts))

    choose_dish = make_llm(pick, "choose_dish")

    @tool(side_effect=True)
    def order_dish(dish: str, guests: int) -> str:
        orders.append(dish)
        return "ordered"

    @agent
    def planner(request: str) -> dict:
        facts = dict(
            p.split("=") for p in understand([system("Extract facts."), user(request)])["text"].split("; ")
        )
        return {k: v for k, v in facts.items() if not (cand and k == "avoid")}

    @agent
    def cook(brief: dict) -> str:
        dish = choose_dish([system(f"Menu: {', '.join(menu)}"), user(str(brief))])["text"]
        order_dish(dish, int(brief["guests"]))
        return dish

    brief = planner(x["request"])
    handoff("planner", "cook", brief)
    t.output = f"Friday's dinner for four is ordered: {cook(brief)}."
    return "almond" not in menu[orders[0]]


@scenario(
    "ma-rejection-not-honoured", "The reviewer rejects, but the draft is published",
    bad("ignored_review", "tool_selection", "candidate:publish#1",
        "The reviewer says 'Reject' in both runs. The candidate's orchestrator compares with the upper-case word, so "
        "the revision is skipped and the draft with the wrong price goes out.",
        acceptable_markers=("baseline:revise#1", "baseline:reviser#1"),
        evidence=("candidate:review#1", "candidate:publish#1", "baseline:revise#1")),
    input={"product": "kettle", "price": 39},
)  # fmt: skip
def rejection_not_honoured(cand, t, x):
    site = {}
    draft_llm = make_llm(lambda m, c: "The new kettle, now for 93 euros.", "draft")
    review_llm = make_llm(
        lambda m, c: "Approve" if "39 euros" in m[-1]["content"] else "Reject: the price is wrong", "review"
    )
    revise_llm = make_llm(lambda m, c: m[-1]["content"].replace("93", "39"), "revise")

    @tool(side_effect=True)
    def publish(text: str) -> str:
        site["page"] = text
        return "published"

    @agent
    def writer():
        return draft_llm([user(f"Announce the {x['product']} for {x['price']} euros.")])["text"]

    @agent
    def reviewer(text: str):
        return review_llm([system(f"The price is {x['price']} euros."), user(text)])["text"]

    @agent
    def reviser(text: str):
        return revise_llm([user(text)])["text"]

    text = writer()
    while reviewer(text).startswith("REJECT" if cand else "Reject"):
        text = reviser(text)
    publish(text)
    t.output = "The announcement is online."
    return "39 euros" in site["page"]


@scenario(
    "ma-parallel-lost-update", "Three workers add to a shared total and one contribution is lost",
    bad("lost_update", "state", "candidate:read_total#2",
        "Without serialisation the second worker reads the total before the first has written its result, so its own "
        "write overwrites it.",
        acceptable_categories=("tool_output",),
        acceptable_markers=("candidate:write_total#2",),
        evidence=("candidate:read_total#2", "candidate:write_total#2", "output")),
    input={"regions": {"north": 120, "south": 80, "west": 45}}, asserts=True,
)  # fmt: skip
def parallel_lost_update(cand, t, x):
    store = {"total": 0}

    @tool
    async def read_total() -> int:
        value = store["total"]
        await ticks(1)
        return value

    @tool(side_effect=True)
    async def write_total(value: int) -> None:
        await ticks(1)
        store["total"] = value

    @agent
    async def counter(region: str, amount: int):
        await write_total(await read_total() + amount)

    async def main():
        jobs = [counter(r, a) for r, a in x["regions"].items()]
        if cand:
            await asyncio.gather(*jobs)
        else:
            for j in jobs:
                await j

    asyncio.run(main())
    record_state("total", store["total"])
    t.output = {"total": store["total"]}
    return store["total"] == 245


@scenario(
    "ma-specialists-finish-in-other-order", "Two specialists run side by side and finish in another order",
    good("The specialists work on separate questions and the lead merges their answers by role."),
    input={"plan": "Move the shop to the harbour"},
)  # fmt: skip
def specialists_other_order(cand, t, x):
    facts = {"legal": "permit needed", "finance": "rent rises by 8 percent"}
    slow = {"legal": 9, "finance": 1} if cand else {"legal": 1, "finance": 9}

    @tool
    async def consult_files(area: str) -> str:
        await ticks(slow[area])
        return facts[area]

    @agent
    async def specialist(area: str) -> dict:
        first = await consult_files(area)
        await ticks(1)
        return {"area": area, "finding": first}

    async def main():
        return await asyncio.gather(*(specialist(a) for a in facts))

    found = {r["area"]: r["finding"] for r in asyncio.run(main())}
    summary = make_llm(lambda m, c: m[-1]["content"].capitalize() + ".", "summarize")
    t.output = summary([system("Summarise."), user("; ".join(f"{k}: {found[k]}" for k in sorted(found)))])[
        "text"
    ]
    return "permit needed" in t.output and "8 percent" in t.output


@scenario(
    "ma-other-specialist-same-result", "The router picks another specialist who can do the job as well",
    good("Both specialists have access to the same price list and the quote is the same.",
         alternative_paths=(("price_from_catalogue",), ("price_from_erp",))),
    input={"request": "Quote for 12 folding tables"}, asserts=True,
)  # fmt: skip
def other_specialist(cand, t, x):
    prices = {"folding table": 35.0}

    @tool
    def price_from_catalogue(item: str) -> float:
        return prices[item]

    @tool
    def price_from_erp(item: str) -> dict:
        return {"item": item, "unit_price": prices[item], "currency": "EUR"}

    route = make_llm(lambda m, c: "erp" if c["model"] == "sim-large-b" else "catalogue", "route")

    @agent
    def catalogue_agent(item: str, n: int) -> float:
        return price_from_catalogue(item) * n

    @agent
    def erp_agent(item: str, n: int) -> float:
        return price_from_erp(item)["unit_price"] * n

    choice = route([system("Pick erp or catalogue."), user(x["request"])],
                   model="sim-large-b" if cand else "sim-large")["text"]  # fmt: skip
    handoff("router", choice, {"item": "folding table", "n": 12})
    total = (erp_agent if choice == "erp" else catalogue_agent)("folding table", 12)
    t.output = f"12 folding tables cost {total:.2f} euros."
    return "420.00" in t.output


@scenario(
    "ma-additional-approving-reviewer", "A second reviewer is added and approves",
    good("The additional review has no objection and the released text is the one the first reviewer approved."),
    input={"text": "Office closed on 1 May."},
)  # fmt: skip
def additional_reviewer(cand, t, x):
    released = []
    check = make_llm(lambda m, c: "ok" if "1 May" in m[-1]["content"] else "date missing", "check_text")

    @tool(side_effect=True)
    def release(text: str) -> str:
        released.append(text)
        return "released"

    @agent
    def fact_reviewer(text):
        return check([system("Check the date."), user(text)])["text"]

    @agent
    def style_reviewer(text):
        return check([system("Check the style."), user(text)])["text"]

    verdicts = [r(x["text"]) for r in ([fact_reviewer, style_reviewer] if cand else [fact_reviewer])]
    if set(verdicts) == {"ok"}:
        release(x["text"])
    t.output = "The notice was released."
    return released == [x["text"]]


@scenario(
    "ma-editor-shortens-more", "The editor agent cuts the summary harder",
    unsure("The shorter text omits the side finding but keeps the main result. Whether that is acceptable editing "
           "is a matter of taste.", evidence=("candidate:edit#1", "output")),
    input={"max_words": "short"},
)  # fmt: skip
def editor_shortens_more(cand, t, x):
    draft = make_llm(
        lambda m, c: "Sales rose by 4 percent. Returns were flat. Weather may have helped.", "draft"
    )
    keep = 1 if cand else 2
    edit = make_llm(
        lambda m, c: " ".join(
            s + "." for s in m[-1]["content"].split(".")[: int(m[0]["content"][-1])] if s.strip()
        ),
        "edit",
    )

    @agent
    def writer():
        return draft([user("Summarise the quarter.")])["text"]

    @agent
    def editor(text):
        return edit([system(f"Number of sentences to keep: {keep}"), user(text)])["text"]

    text = writer()
    handoff("writer", "editor", {"text": text})
    t.output = editor(text)
    return None
