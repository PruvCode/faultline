"""Pulling fields and totals out of documents."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import re

from faultline import artifact, tool

from ..base import bad, good, scenario
from ..common import make_llm, system, ticks, user


@scenario(
    "doc-chunk-splits-row", "Smaller chunks cut a table row in half",
    bad("chunk_boundary_loss", "tool_argument", "candidate:split_text#1",
        "The new chunk size ends a chunk inside the row 'Cable 45.00'. Neither half is a valid row, so the item "
        "(and later the last row, for the same reason) is missing from the total.",
        acceptable_categories=("tool_output", "context"), acceptable_markers=("candidate:extract_rows#1",),
        evidence=("candidate:split_text#1", "candidate:extract_rows#1", "output")),
    input={"document": "receipt-88"}, asserts=True,
)  # fmt: skip
def chunk_splits_row(cand, t, x):
    text = "Lamp 30.00\nCable 45.00\nDesk 210.00\nChair 99.00\nPen 2.50\n"

    @tool
    def split_text(document: str, size: int) -> list:
        return [text[i : i + size] for i in range(0, len(text), size)]

    def policy(m, cfg):
        return json.dumps(
            [[n, float(p)] for n, p in re.findall(r"^(\w+) (\d+\.\d\d)$", m[-1]["content"], re.M)]
        )

    extract_rows = make_llm(policy, "extract_rows")
    rows = []
    for chunk in split_text(x["document"], 17 if cand else 35):
        rows += json.loads(extract_rows([system("Return rows as JSON."), user(chunk)])["text"])
    t.output = {"items": len(rows), "total": sum(p for _, p in rows)}
    return t.output["total"] == 386.5


@scenario(
    "doc-ocr-misreads-digit", "OCR misreads one digit on the fourth of six pages",
    bad("wrong_value_in_tool_output", "tool_output", "candidate:ocr_page#4",
        "The other OCR engine reads 3150 as 8150 on page four. The rest of the pipeline is unchanged and adds up "
        "the wrong number.",
        evidence=("candidate:ocr_page#4", "candidate:add_amount#4", "output")),
    input={"file": "statement.pdf", "pages": 6}, rules=[{"max_calls": ["ocr_page", 6]}],
)  # fmt: skip
def ocr_misreads_digit(cand, t, x):
    paid = [1200, 480, 975, 3150, 60, 410]
    total = [0]

    @tool
    def ocr_page(file: str, page: int) -> dict:
        amount = 8150 if cand and page == 4 else paid[page - 1]
        # The engines also report slightly different confidences, which means nothing.
        return {"text": f"Page {page}  Amount paid: {amount}", "confidence": 0.97 if cand else 0.96}

    @tool
    def add_amount(amount: int) -> int:
        total[0] += amount
        return total[0]

    for page in range(1, x["pages"] + 1):
        add_amount(int(ocr_page(x["file"], page)["text"].rsplit(" ", 1)[1]))
    t.output = f"The statement lists payments of {total[0]} in total."
    return total[0] == sum(paid)


@scenario(
    "doc-due-date-confusion", "The extractor puts the invoice date into the due date",
    bad("field_confusion", "model_decision", "candidate:extract_fields#1",
        "With the shortened prompt the model copies the invoice date into due_date. The JSON is well-formed and is "
        "stored without complaint; the payment run then pays a month early.",
        acceptable_categories=("context",),
        acceptable_markers=("candidate:store_invoice#1",),
        evidence=("candidate:extract_fields#1", "candidate:schedule_payment#1")),
    input={"document": "INV-7"},
)  # fmt: skip
def due_date_confusion(cand, t, x):
    payments = {}

    @tool
    def read_document(document: str) -> str:
        return "Invoice INV-7\nInvoice date: 2026-03-01\nPayment due: 2026-03-31\nTotal: 810.00"

    @tool(side_effect=True)
    def store_invoice(number: str, issued: str, due: str, total: float) -> str:
        return "stored"

    @tool(side_effect=True)
    def schedule_payment(number: str, on: str) -> str:
        payments[number] = on
        return "scheduled"

    def policy(m, cfg):
        dates = re.findall(r"\d{4}-\d\d-\d\d", m[-1]["content"])
        due = dates[1] if "the due date is not the invoice date" in m[0]["content"] else dates[0]
        return json.dumps({"number": "INV-7", "issued": dates[0], "due": due, "total": 810.0})

    prompt = "Extract number, issued, due and total as JSON."
    if not cand:
        prompt += " Note: the due date is not the invoice date."
    text = read_document(x["document"])
    f = json.loads(make_llm(policy, "extract_fields")([system(prompt), user(text)])["text"])
    store_invoice(f["number"], f["issued"], f["due"], f["total"])
    schedule_payment(f["number"], f["due"])
    t.output = "Invoice INV-7 processed."
    return payments == {"INV-7": "2026-03-31"}


@scenario(
    "doc-other-chunking-same-fields", "Larger chunks, fewer calls, same fields",
    good("The clauses all lie within one chunk under either size, so the union of the extracted clauses is the same."),
    input={"document": "contract-12"}, asserts=True,
)  # fmt: skip
def other_chunking(cand, t, x):
    clauses = ["Term: 24 months.", "Notice: 60 days.", "Penalty: 5 percent.", "Law: Danish law."]
    paragraphs = [c + " " + "Boilerplate text follows here. " * 6 for c in clauses]

    @tool
    def load_paragraphs(document: str, per_chunk: int) -> list:
        return ["\n".join(paragraphs[i : i + per_chunk]) for i in range(0, len(paragraphs), per_chunk)]

    extract = make_llm(
        lambda m, c: json.dumps(dict(re.findall(r"(Term|Notice|Penalty|Law): ([^.]+)\.", m[-1]["content"]))),
        "extract_clauses",
    )
    fields = {}
    for chunk in load_paragraphs(x["document"], 2 if cand else 1):
        fields |= json.loads(extract([system("Extract clauses."), user(chunk)])["text"])
    t.output = fields
    return fields == {"Term": "24 months", "Notice": "60 days", "Penalty": "5 percent", "Law": "Danish law"}


@scenario(
    "doc-date-written-out", "The model writes the date in words and the next step normalises it",
    good("'2 May 1990' and '1990-05-02' are the same day. The normaliser maps both to the same value before anything "
         "is stored."),
    input={"document": "passport"},
)  # fmt: skip
def date_written_out(cand, t, x):
    stored = []

    def policy(m, cfg):
        name, born = re.search(r"Name: (.+) Born: (.+)", m[-1]["content"]).groups()
        if cfg["model"] == "sim-large-b":
            born = "2 May 1990"
        return json.dumps({"name": name, "born": born})

    @tool
    def normalise_date(text: str) -> str:
        fmt = "%Y-%m-%d" if text[:4].isdigit() else "%d %B %Y"
        return dt.datetime.strptime(text, fmt).date().isoformat()

    @tool(side_effect=True)
    def save_person(name: str, born: str) -> str:
        stored.append((name, born))
        return "saved"

    extract = make_llm(policy, "extract_person")
    person = json.loads(extract([user("Name: Ana Silva Born: 1990-05-02")],
                                model="sim-large-b" if cand else "sim-large")["text"])  # fmt: skip
    save_person(person["name"], normalise_date(person["born"]))
    t.output = "Ana Silva saved."
    return stored == [("Ana Silva", "1990-05-02")]


@scenario(
    "doc-pages-finish-out-of-order", "Pages are recognised in parallel and finish in another order",
    good("The text is assembled by page number, so the stored document is byte for byte the same."),
    input={"pages": 40}, asserts=True,
)  # fmt: skip
def pages_out_of_order(cand, t, x):
    body = [f"Paragraph {i}." for i in range(x["pages"])]

    @tool
    async def recognise(page: int) -> str:
        await ticks(page * 7 % 13 if cand else page)
        return body[page]

    async def main():
        return await asyncio.gather(*(recognise(p) for p in range(x["pages"])))

    text = " ".join(asyncio.run(main()))
    artifact("scan.txt", text)
    t.output = {"text": text}
    return text == " ".join(body)
