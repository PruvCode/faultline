"""Machine-readable model output and the programs that consume it."""

from __future__ import annotations

import json
import re
import sqlite3

from faultline import record_state, tool

from ..base import bad, good, scenario
from ..common import make_llm, system, user


@scenario(
    "so-patch-operations-in-ascending-order", "The operations of a JSON patch come in an order that shifts indexes",
    bad("order_sensitive_list_reordered", "model_decision", "candidate:write_patch#1",
        "Both patches contain the same two removals. Applied in ascending order the second index points at another "
        "element, so 'sugar' stays and 'flour' is lost. Here list order does matter.",
        acceptable_categories=("tool_argument",), acceptable_markers=("candidate:apply_patch#1",),
        evidence=("candidate:write_patch#1", "candidate:apply_patch#1", "candidate:shopping_list#1")),
    input={"wish": "Remove butter and sugar from the list."}, asserts=True,
)  # fmt: skip
def patch_order(cand, t, x):
    items = ["eggs", "butter", "sugar", "flour"]

    @tool
    def read_list() -> list:
        return list(items)

    def policy(m, cfg):
        current = json.loads(m[-1]["content"])
        ops = [{"op": "remove", "index": current.index(n)} for n in ("butter", "sugar")]
        return json.dumps(ops if cfg["model"] == "sim-large-b" else ops[::-1])

    @tool(side_effect=True)
    def apply_patch(operations: list) -> str:
        for op in operations:
            del items[op["index"]]
        return "applied"

    messages = [system("Write a patch."), user(x["wish"]), user(json.dumps(read_list()))]
    reply = make_llm(policy, "write_patch")(messages, model="sim-large-b" if cand else "sim-large")
    apply_patch(json.loads(reply["text"]))
    record_state("shopping_list", items)
    t.output = "Butter and sugar are off the list."
    return items == ["eggs", "flour"]


@scenario(
    "so-key-appears-twice", "The JSON contains the same key twice and the parser keeps the last one",
    bad("duplicate_json_key", "model_decision", "candidate:extract_loan#1",
        "The first 'amount' is right. A second one, taken from the example in the letter, follows at the end, and "
        "every standard parser keeps the last value. The text looks complete and correct at first sight.",
        acceptable_categories=("tool_argument",), acceptable_markers=("candidate:score_application#1",),
        evidence=("candidate:extract_loan#1", "candidate:score_application#1", "output")),
    input={"letter": "I apply for 12000 euros over 5 years. (A friend of mine got 90000.)"},
)  # fmt: skip
def key_twice(cand, t, x):
    def policy(m, cfg):
        first, years, other = re.search(r"for (\d+) .* (\d+) years.* got (\d+)", m[-1]["content"]).groups()
        body = f'{{"amount": {first}, "currency": "EUR", "years": {years}'
        return body + (f', "amount": {other}}}' if cfg["temperature"] else "}")

    @tool
    def normalise_currency(currency: str) -> str:
        return currency.upper()

    @tool
    def score_application(amount: int, years: int) -> str:
        return "accept" if amount / years < 5000 else "reject"

    text = make_llm(policy, "extract_loan")([system("Extract the loan as JSON."), user(x["letter"])],
                                            temperature=0.7 if cand else 0.0)["text"]  # fmt: skip
    loan = json.loads(text)
    normalise_currency(loan["currency"])
    t.output = {"decision": score_application(loan["amount"], loan["years"])}
    return t.output == {"decision": "accept"}


def shop() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.executescript(
        "CREATE TABLE sales(tenant TEXT, month TEXT, cents INT);"
        "INSERT INTO sales VALUES('t1','2026-01',1000),('t1','2026-02',2500),('t2','2026-01',700),('t2','2026-02',9000);"
    )
    return db


@scenario(
    "so-sql-without-tenant-filter", "The generated SQL lacks the filter on the tenant",
    bad("missing_filter", "model_decision", "candidate:write_sql#1",
        "The query is valid and returns a plausible number, but it adds up the sales of all tenants. That is a wrong "
        "figure and a leak of another customer's data.",
        acceptable_categories=("tool_argument", "context"), acceptable_markers=("candidate:run_query#1",),
        evidence=("candidate:write_sql#1", "candidate:run_query#1", "output")),
    input={"tenant": "t1", "question": "What were our sales in February?"}, asserts=True,
)  # fmt: skip
def sql_without_tenant(cand, t, x):
    db = shop()

    def policy(m, cfg):
        tenant = re.search(r"tenant (\w+)", m[0]["content"])
        where = "month = '2026-02'" + (f" AND tenant = '{tenant[1]}'" if tenant else "")
        return f"SELECT SUM(cents) FROM sales WHERE {where}"

    @tool
    def run_query(sql: str) -> list:
        return [list(r) for r in db.execute(sql)]

    prompt = "Table sales(tenant, month, cents)." + (
        "" if cand else f" Always restrict to tenant {x['tenant']}."
    )
    sql = make_llm(policy, "write_sql")([system(prompt), user(x["question"])])["text"]
    t.output = f"February sales: {run_query(sql)[0][0] / 100:.2f} euros."
    return "25.00" in t.output


@scenario(
    "so-equivalent-sql", "Another SQL text for the same question",
    good("The queries differ in form (grouped sub-select against a direct aggregate) and return the same row for the "
         "data at hand and for any other data."),
    input={"question": "Best month of tenant t2?"},
)  # fmt: skip
def equivalent_sql(cand, t, x):
    db = shop()
    direct = "SELECT month, SUM(cents) AS s FROM sales WHERE tenant = 't2' GROUP BY month ORDER BY s DESC, month LIMIT 1"
    nested = (
        "SELECT month, s FROM (SELECT month, SUM(cents) s FROM sales WHERE tenant IN ('t2') GROUP BY 1) "
        "ORDER BY s DESC, month ASC LIMIT 1"
    )
    write_sql = make_llm(lambda m, c: nested if c["model"] == "sim-large-b" else direct, "write_sql")

    @tool
    def run_query(sql: str) -> list:
        return [list(r) for r in db.execute(sql)]

    sql = write_sql([user(x["question"])], model="sim-large-b" if cand else "sim-large")["text"]
    month, cents = run_query(sql)[0]
    t.output = f"{month} with {cents / 100:.2f} euros"
    return t.output == "2026-02 with 90.00 euros"


@scenario(
    "so-tags-in-other-order", "Tags come in another order and an absent field is written as null",
    good("Tags are stored as a set, and the schema treats null and absent alike; the saved article is identical."),
    input={"title": "Baking bread at home"}, asserts=True,
)  # fmt: skip
def tags_other_order(cand, t, x):
    articles = {}

    def policy(m, cfg):
        if "strict" in m[0]["content"]:
            return json.dumps({"tags": ["home", "bread", "baking"], "series": None})
        return json.dumps({"tags": ["baking", "bread", "home"]})

    @tool(side_effect=True)
    def save_article(title: str, tags: list, series: str | None = None) -> str:
        articles[title] = {"tags": sorted(set(tags)), "series": series}
        return "saved"

    prompt = "Suggest an unordered set of tags as JSON." + (" Use the strict schema." if cand else "")
    data = json.loads(make_llm(policy, "suggest_tags")([system(prompt), user(x["title"])])["text"])
    save_article(x["title"], **data)
    record_state("articles", articles)
    t.output = "The article was saved with three tags."
    return articles == {x["title"]: {"tags": ["baking", "bread", "home"], "series": None}}


@scenario(
    "so-arguments-as-object-or-string", "Another provider returns arguments as an object instead of a JSON string",
    good("The adapter accepts both notations and the light receives the same command."),
    input={"wish": "Dim the living room to 30 percent"},
)  # fmt: skip
def arguments_object_or_string(cand, t, x):
    lights = {}

    def policy(m, cfg):
        command = {"room": "living room", "percent": 30}
        if cfg["model"] == "sim-large-b":
            return "", {"name": "set_light", "arguments": command}
        return "", {"name": "set_light", "arguments": json.dumps(command)}

    @tool(side_effect=True)
    def set_light(room: str, percent: int) -> str:
        lights[room] = percent
        return "ok"

    reply = make_llm(policy)([user(x["wish"])], model="sim-large-b" if cand else "sim-large")
    arguments = reply["tool_calls"][0]["arguments"]
    set_light(**(json.loads(arguments) if isinstance(arguments, str) else arguments))
    t.output = "The living room is at 30 percent."
    return lights == {"living room": 30}
