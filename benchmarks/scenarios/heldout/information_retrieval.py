"""Question answering over small document collections."""

from __future__ import annotations

import re

from faultline import memory_read, retrieval, tool

from ..base import bad, good, scenario
from ..common import got, loop, make_llm, rank, system, use, user


@scenario(
    "ir-score-threshold-too-strict", "A stricter relevance threshold filters out the right document",
    bad("threshold_filters_relevant", "retrieval", "candidate:vector_search#1",
        "The same query is sent with a higher min_score. The only relevant passage scores just below it, the result "
        "is empty, and the assistant says that nothing is known.",
        acceptable_categories=("tool_argument",),
        evidence=("candidate:vector_search#1", "output")),
    input={"question": "Is the lab open on Sunday afternoon?"},
)  # fmt: skip
def score_threshold(cand, t, x):
    vectors = {"lab-hours": (0.8, 0.6), "canteen": (0.1, 0.99), "parking": (0.0, 1.0)}
    texts = {
        "lab-hours": "The lab is closed on Sundays.",
        "canteen": "Lunch from 11.",
        "parking": "Use lot B.",
    }

    @retrieval
    def vector_search(question: str, k: int, min_score: float) -> list:
        qx, qy = (0.98, 0.2)
        hits = [{"id": d, "score": round(a * qx + b * qy, 3)} for d, (a, b) in vectors.items()]
        return sorted((h for h in hits if h["score"] >= min_score), key=lambda h: -h["score"])[:k]

    @tool
    def load_passages(ids: list) -> list:
        return [texts[i] for i in ids]

    hits = vector_search(x["question"], k=1, min_score=0.92 if cand else 0.75)
    passages = load_passages([h["id"] for h in hits])
    answer = make_llm(
        lambda m, c: (
            "No, it is closed on Sundays."
            if "closed on Sun" in m[-1]["content"]
            else "I found nothing on that."
        ),
        "answer",
    )
    t.output = answer(
        [system("Answer from the passages."), user("\n".join(passages) + "\n" + x["question"])]
    )["text"]
    return t.output.startswith("No,")


@scenario(
    "ir-citation-points-elsewhere", "The answer is right but its citation points to another source",
    bad("citation_mismatch", "outcome", "output",
        "Search, reading and the model's answer '... [3]' are the same. The renderer resolves [3] against a sorted "
        "list instead of the list the model saw, so the published link leads to an unrelated page.",
        evidence=("output", "baseline:write_answer#1")),
    input={"question": "How long does a heat pump last?"}, asserts=True,
)  # fmt: skip
def citation_points_elsewhere(cand, t, x):
    pages = {
        "solar.example/panels": "Solar panels: a pump is not needed.",
        "heating.example/pumps": "A heat pump lasts about 20 years.",
        "boats.example/pumps": "A bilge pump lasts five years.",
    }

    @retrieval
    def find_pages(query: str) -> list:
        return ["boats.example/pumps", "solar.example/panels", "heating.example/pumps"]

    @tool
    def open_pages(urls: list) -> list:
        return [pages[u] for u in urls]

    urls = find_pages("heat pump life time")
    context = "\n".join(f"[{i}] {p}" for i, p in enumerate(open_pages(urls), 1))

    def policy(m, cfg):
        n, years = re.search(r"\[(\d)\] A heat pump lasts (about \d+ years)", m[-1]["content"]).groups()
        return f"A heat pump lasts {years} [{n}]."

    text = make_llm(policy, "write_answer")([user(f"{context}\n{x['question']}")])["text"]
    cited = int(re.search(r"\[(\d)\]", text)[1])
    source = (sorted(urls) if cand else urls)[cited - 1]
    t.output = {"answer": text, "source": source}
    return "heat pump" in pages[source]


@scenario(
    "ir-second-hop-follows-wrong-entity", "The second hop of a three-hop question follows the company, not its founder",
    bad("wrong_entity_in_multi_hop", "model_decision", "candidate:plan_hop#2",
        "The first hop is phrased a little differently and finds the same page. In the second hop the model looks "
        "up the company's seat instead of the founder's birthplace; the third hop is consistent with that mistake.",
        acceptable_categories=("tool_argument", "context"), acceptable_markers=("candidate:lookup#2",),
        evidence=("candidate:plan_hop#2", "candidate:lookup#2", "output")),
    input={"question": "Which river flows through the birthplace of Norvik's founder?"}, asserts=True,
)  # fmt: skip
def second_hop(cand, t, x):
    facts = {
        "Norvik": "Norvik is a ferry line from Bergen, founded by Tora Lund.",
        "Tora Lund": "Tora Lund was born in Trondheim.",
        "Bergen": "Bergen is a coastal city. No river of note flows through it, only the Mollendal stream.",
        "Trondheim": "Trondheim lies on the river Nidelva.",
    }

    @retrieval
    def lookup(entity: str) -> str:
        return facts[entity.removeprefix("company ")]

    def policy(m, cfg):
        seen = [c["content"] for c in m if c["role"] == "tool"]
        careful = "one relation at a time" in m[0]["content"]
        if not seen:
            return "Norvik" if careful else "company Norvik"
        if len(seen) == 1:
            return (
                re.search(r"founded by (\w+ \w+)", seen[0])[1]
                if careful
                else re.search(r"from (\w+)", seen[0])[1]
            )
        if len(seen) == 2 and "born in" in seen[1]:
            return re.search(r"born in (\w+)", seen[1])[1]
        river = re.search(r"river (\w+)\.", seen[-1])
        return "ANSWER " + (river[1] if river else "Mollendal")

    plan_hop = make_llm(policy, "plan_hop")
    prompt = "Name the next entity to look up." + ("" if cand else " Resolve one relation at a time.")
    messages = [system(prompt), user(x["question"])]
    for _ in range(5):
        step = plan_hop(messages)["text"]
        if step.startswith("ANSWER"):
            break
        messages += [
            {"role": "assistant", "content": step},
            {"role": "tool", "name": "lookup", "content": lookup(step)},
        ]
    t.output = f"The {step.removeprefix('ANSWER ')}."
    return t.output == "The Nidelva."


@scenario(
    "ir-smaller-result-pages", "The archive is read in pages of 5 instead of 10",
    good("Reading continues until the last page, so the collected set of 60 letters and the count are the same."),
    input={"topic": "letters from 1911"}, asserts=True,
)  # fmt: skip
def smaller_result_pages(cand, t, x):
    archive = [{"id": i, "year": 1911 if i % 4 == 0 else 1912} for i in range(60)]

    @tool
    def list_letters(offset: int, limit: int) -> dict:
        page = archive[offset : offset + limit]
        return {"letters": page, "more": offset + limit < len(archive)}

    limit, offset, letters = 5 if cand else 10, 0, []
    while True:
        page = list_letters(offset, limit)
        letters += page["letters"]
        offset += limit
        if not page["more"]:
            break
    t.output = {"found": sum(entry["year"] == 1911 for entry in letters)}
    return t.output == {"found": 15}


@scenario(
    "ir-answer-from-cache", "A cached article is used instead of fetching it again",
    good("The cache holds the current version of the article, so the model sees the same text and answers the same."),
    input={"question": "Who painted the ceiling?"},
)  # fmt: skip
def answer_from_cache(cand, t, x):
    origin = {"chapel": "The ceiling was painted by Michelangelo between 1508 and 1512."}
    cache = dict(origin) if cand else {}

    @tool
    def fetch_article(slug: str) -> str:
        return origin[slug]

    text = memory_read("article_cache", cache.get, "chapel")
    if text is None:
        text = fetch_article("chapel")
    answer = make_llm(lambda m, c: re.search(r"by (\w+)", m[-1]["content"])[1] + " painted it.", "answer")
    t.output = answer([system(x["question"]), user(text)])["text"]
    return t.output == "Michelangelo painted it."


@scenario(
    "ir-hits-in-other-order", "A new ranker returns the same two passages in reverse with other scores",
    good("Both facts needed are still in the context. The answer is worded differently and states the same height "
         "and year."),
    input={"question": "How tall is the tower and when was it finished?"}, asserts=True,
)  # fmt: skip
def hits_in_other_order(cand, t, x):
    passages = {"height": "The tower is 330 metres tall.", "history": "The tower was finished in 1889."}

    @retrieval
    def search_guide(query: str) -> list:
        hits = rank(query, passages, 2)
        return [{**h, "score": round(1 / (i + 2), 3)} for i, h in enumerate(reversed(hits))] if cand else hits

    def policy(m, cfg):
        hits = got(m, "search_guide")
        if not hits:
            return use("search_guide", query="tower tall finished")
        joined = " ".join(h["text"] for h in hits[0])
        height, year = re.search(r"(\d+) metres", joined)[1], re.search(r"in (\d+)", joined)[1]
        if hits[0][0]["id"] == "history":
            return f"Finished in {year}, the tower stands {height} metres tall."
        return f"It is {height} metres tall and was finished in {year}."

    t.output = loop(
        make_llm(policy), {"search_guide": search_guide}, [system("Use the guide."), user(x["question"])]
    )
    return "330" in t.output and "1889" in t.output
