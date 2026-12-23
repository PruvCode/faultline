"""Question answering over small document collections."""

from __future__ import annotations

import asyncio
import re

from faultline import retrieval, tool

from ..base import bad, good, scenario, unsure
from ..common import got, loop, make_llm, rank, system, ticks, use, user


@scenario(
    "ir-stale-index", "The search index misses the latest policy revision",
    bad("stale_retrieval", "retrieval", "candidate:search_docs#1",
        "Question and code are the same; the index still serves the superseded leave policy, so the model answers "
        "faithfully from outdated text.",
        evidence=("candidate:search_docs#1", "candidate:chat#1"), required_tools=("search_docs",)),
    input={"question": "How many weeks of parental leave do we offer?"}, asserts=True,
)  # fmt: skip
def stale_index(cand, t, x):
    published = {
        "leave-policy": "Parental leave policy: employees receive 16 weeks of paid parental leave.",
        "travel-policy": "Travel policy: book economy class for flights under six hours.",
        "holiday-list": "Public holidays observed by the office each year.",
    }
    index = dict(published)
    published["leave-policy"] = "Parental leave policy: employees receive 20 weeks of paid parental leave."
    if not cand:  # the nightly job re-indexes changed documents
        index = dict(published)

    @retrieval
    def search_docs(query: str, k: int = 2) -> list:
        return rank(query, index, k)

    def policy(m, cfg):
        weeks = re.search(r"(\d+) weeks", m[-1]["content"])
        return f"We offer {weeks[1]} weeks of paid parental leave." if weeks else "The policy does not say."

    chat = make_llm(policy)
    hits = search_docs(x["question"])
    context = "\n".join(h["text"] for h in hits)
    t.output = chat([system("Answer from the context."), user(f"{context}\n\nQ: {x['question']}")])["text"]
    current = re.search(r"\d+ weeks", published["leave-policy"])[0]
    return current in t.output


@scenario(
    "ir-query-loses-year", "The query rewriter drops the year",
    bad("query_rewrite_drops_constraint", "model_decision", "candidate:rewrite_query#1",
        "The smaller model rewrites the same question without '2025'; search then returns the 2024 report, which is "
        "the correct result for the wrong query.",
        acceptable_categories=("tool_argument",), acceptable_markers=("candidate:search_reports#1",),
        evidence=("candidate:rewrite_query#1", "candidate:search_reports#1", "output")),
    input={"question": "What was Acme's annual revenue in 2025, please?"},
)  # fmt: skip
def query_loses_year(cand, t, x):
    reports = {
        "acme-ar-24": "Acme annual report 2024. Revenue: 48.1 million euros.",
        "acme-ar-25": "Acme annual report 2025. Revenue: 55.3 million euros.",
        "bolt-ar-25": "Bolt annual report 2025. Revenue: 12.9 million euros.",
    }

    def rewrite(m, cfg):
        q = "acme annual revenue"
        return q if cfg["model"] == "sim-small" else q + " 2025"

    rewrite_query = make_llm(rewrite, "rewrite_query")

    @retrieval
    def search_reports(query: str) -> list:
        return rank(query, reports, 1)

    q = rewrite_query([system("Rewrite as a search query."), user(x["question"])],
                      model="sim-small" if cand else "sim-large")["text"]  # fmt: skip
    top = search_reports(q)[0]
    t.output = "Acme's annual revenue was " + re.search(r"[\d.]+ million euros", top["text"])[0]
    return "55.3" in t.output


@scenario(
    "ir-context-budget-cuts-warning", "A context budget cuts the one relevant note out of a long survey",
    bad("context_truncation", "context", "candidate:synthesize#1",
        "All 54 research steps are identical. The final prompt is cut to a character budget, which removes the note "
        "on warfarin, so the synthesis reports no interaction.",
        evidence=("candidate:synthesize#1", "output")),
    input={"drug": "aspirin", "medicines": 18}, asserts=True,
)  # fmt: skip
def context_budget(cand, t, x):
    names = ["metformin", "lisinopril", "atorvastatin", "omeprazole", "amlodipine", "sertraline", "levothyroxine",
             "albuterol", "gabapentin", "losartan", "montelukast", "pantoprazole", "citalopram", "tamsulosin",
             "allopurinol", "warfarin", "ranitidine", "cetirizine"]  # fmt: skip
    leaflets = {
        n: f"{n} leaflet. Taken with aspirin: "
        + ("MAJOR interaction, bleeding risk." if n == "warfarin" else "no known interaction.")
        for n in names
    }

    @retrieval
    def search_leaflets(query: str) -> list:
        return [h["id"] for h in rank(query, leaflets, 1)]

    @tool
    def open_leaflet(name: str) -> str:
        return leaflets[name]

    take_note = make_llm(
        lambda m, c: m[-1]["content"].replace(" leaflet. Taken with aspirin", ""), "take_note"
    )

    def policy(m, cfg):
        major = re.findall(r"(\w+): MAJOR", m[-1]["content"])
        return "Avoid combining with: " + ", ".join(major) if major else "No major interactions were found."

    synthesize = make_llm(policy, "synthesize")
    notes = []
    for n in names:
        found = search_leaflets(f"{n} aspirin")
        notes.append(take_note([user(open_leaflet(found[0]))])["text"])
    body = "\n".join(notes)
    t.output = synthesize([system("List major interactions."), user(body[:420] if cand else body)])["text"]
    return "warfarin" in t.output


@scenario(
    "ir-snippet-instead-of-page", "Two harmless rewordings, then the agent reads only a snippet",
    bad("insufficient_reading_tool", "model_decision", "candidate:chat#3",
        "The new prompt first only changes the word order of two queries, with identical hits. The first decision "
        "that matters is the third: opening the snippet, which ends before the exception for contractors.",
        acceptable_categories=("tool_selection", "context"),
        acceptable_markers=("candidate:open_snippet#1", "baseline:open_page#1"),
        evidence=("candidate:open_snippet#1", "output"),
        required_tools=("search_handbook", "search_handbook", "open_page")),
    input={"question": "Do contractors get the home office allowance?"},
)  # fmt: skip
def snippet_instead_of_page(cand, t, x):
    handbook = {
        "allowances": "Home office allowance: everyone who works for us gets 400 euros per year. "
        "Exception: contractors are not eligible.",
        "contracts": "Contractors are people engaged through an agency.",
        "parking": "Parking permits are issued by reception.",
    }

    @retrieval
    def search_handbook(query: str) -> list:
        return [h["id"] for h in rank(query, handbook, 1)]

    @tool
    def open_page(page: str) -> str:
        return handbook[page]

    @tool
    def open_snippet(page: str) -> str:
        return handbook[page][:80]

    def policy(m, cfg):
        quick = "quick" in m[0]["content"]
        n = len(got(m, "search_handbook"))
        if n == 0:
            return use("search_handbook", query="allowance home office" if quick else "home office allowance")
        if n == 1:
            return use("search_handbook", query="agency contractors" if quick else "contractors agency")
        read = got(m, "open_page") + got(m, "open_snippet")
        if not read:
            return use("open_snippet" if quick else "open_page", page=got(m, "search_handbook")[0][0])
        return (
            "No, contractors are not eligible."
            if "not eligible" in read[0]
            else "Yes, everyone gets 400 euros."
        )

    prompt = "Answer from the handbook." + (" Be quick." if cand else "")
    tools = {"search_handbook": search_handbook, "open_page": open_page, "open_snippet": open_snippet}
    t.output = loop(make_llm(policy), tools, [system(prompt), user(x["question"])])
    return t.output.startswith("No")


@scenario(
    "ir-reworded-query-same-hits", "An equally priced model words its query differently and finds the same pages",
    good("The new wording retrieves the same documents in the same order and the answer states the same fact."),
    input={"question": "When was the harbour bridge opened?"},
)  # fmt: skip
def reworded_query(cand, t, x):
    pages = {
        "bridge": "The harbour bridge was opened in 1932 after eight years of construction.",
        "opera": "The opera house was completed in 1973.",
    }

    @retrieval
    def search_wiki(query: str) -> list:
        return [{"id": h["id"], "text": h["text"]} for h in rank(query, pages, 1)]

    def policy(m, cfg):
        b = cfg["model"] == "sim-large-b"
        if not got(m, "search_wiki"):
            return use("search_wiki", query="opening year harbour bridge" if b else "harbour bridge opened")
        year = re.search(r"\d{4}", got(m, "search_wiki")[0][0]["text"])[0]
        return f"The bridge opened in {year}." if b else f"It was opened in {year}."

    chat = make_llm(policy)
    t.output = loop(chat, {"search_wiki": search_wiki}, [system("Use search."), user(x["question"])],
                    model="sim-large-b" if cand else "sim-large")  # fmt: skip
    return "1932" in t.output


@scenario(
    "ir-parallel-fetch-order", "Four sources are fetched at once and arrive in another order",
    good("The four reads are independent and are combined by source, not by arrival."),
    input={"city": "Oslo"}, asserts=True,
)  # fmt: skip
def parallel_fetch_order(cand, t, x):
    sources = {"weather": "rain", "transit": "on time", "events": "jazz festival", "air": "good"}
    delay = {"weather": 1, "transit": 7, "events": 3, "air": 5} if cand else dict.fromkeys(sources, 2)

    @tool
    async def fetch_source(name: str, city: str) -> dict:
        await ticks(delay[name])
        return {"source": name, "value": sources[name]}

    async def main():
        got_ = []

        async def one(name):
            got_.append(await fetch_source(name, x["city"]))

        await asyncio.gather(*(one(n) for n in sources))
        return got_

    facts = {r["source"]: r["value"] for r in asyncio.run(main())}
    t.output = (
        f"{x['city']}: weather {facts['weather']}, transit {facts['transit']}, tonight {facts['events']}."
    )
    return facts == sources


@scenario(
    "ir-answer-less-precise", "The answer is rounded",
    unsure("The rounded share is not false, but whether 'about 40%' is good enough depends on a precision "
           "requirement nobody wrote down.", evidence=("output", "candidate:chat#2")),
    input={"question": "What share of energy came from wind?"},
)  # fmt: skip
def less_precise(cand, t, x):
    stats = {"energy": "Energy mix last year: wind 41.7 percent, hydro 30.1 percent, other 28.2 percent."}

    @retrieval
    def search_stats(query: str) -> list:
        return rank(query, stats, 1)

    def policy(m, cfg):
        hits = got(m, "search_stats")
        if not hits:
            return use("search_stats", query="energy wind")
        share = float(re.search(r"wind ([\d.]+)", hits[0][0]["text"])[1])
        return (
            f"About {round(share, -1):.0f}% came from wind."
            if "brief" in m[0]["content"]
            else f"Wind: {share}%."
        )

    prompt = "Answer with sources." + (" Keep it brief." if cand else "")
    t.output = loop(make_llm(policy), {"search_stats": search_stats}, [system(prompt), user(x["question"])])
    return None
