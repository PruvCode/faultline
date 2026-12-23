"""Pulling fields and totals out of documents."""

from __future__ import annotations

import json
import re
from collections import Counter

from faultline import tool

from ..base import bad, good, scenario
from ..common import make_llm, system, user


@scenario(
    "doc-fields-carried-over", "A value from the previous document fills a gap in the next one",
    bad("context_contamination", "context", "candidate:extract_contract#2",
        "The conversation is not reset between documents. The second contract states no deposit; the model takes the "
        "deposit of the first one from the history instead of reporting null.",
        acceptable_categories=("model_decision",), acceptable_markers=("candidate:save_contract#2",),
        evidence=("candidate:extract_contract#2", "candidate:save_contract#2")),
    input={"contracts": 3},
)  # fmt: skip
def fields_carried_over(cand, t, x):
    texts = ["Rent 900, deposit 1800.", "Rent 750. No further payments.", "Rent 1200, deposit 2400."]
    saved = []

    def policy(m, cfg):
        everything = [c["content"] for c in m if c["role"] == "user"]
        deposits = re.findall(r"deposit (\d+)", " ".join(everything))
        own = re.findall(r"deposit (\d+)", everything[-1])
        value = own or deposits[-1:]
        rent = int(re.search(r"Rent (\d+)", everything[-1])[1])
        return json.dumps({"rent": rent, "deposit": int(value[0]) if value else None})

    extract = make_llm(policy, "extract_contract")

    @tool(side_effect=True)
    def save_contract(rent: int, deposit: int | None) -> int:
        saved.append((rent, deposit))
        return len(saved)

    messages = [system("Extract rent and deposit as JSON, null when absent.")]
    for text in texts:
        if not cand:
            messages = messages[:1]
        messages.append(user(text))
        reply = extract(messages)["text"]
        messages.append({"role": "assistant", "content": reply})
        save_contract(**json.loads(reply))
    t.output = f"{len(saved)} contracts saved."
    return saved == [(900, 1800), (750, None), (1200, 2400)]


@scenario(
    "doc-attachments-cut-off", "The mail service lists only the first twenty attachments",
    bad("incomplete_listing", "tool_output", "candidate:list_attachments#1",
        "The listing silently ends after twenty of twenty-six attachments. Each listed file is handled correctly in "
        "the following sixty steps, and the last six are never seen.",
        acceptable_markers=("baseline:download#21",), acceptable_categories=("tool_selection",),
        evidence=("candidate:list_attachments#1", "baseline:download#21", "output")),
    input={"mail": "claims"}, asserts=True,
)  # fmt: skip
def attachments_cut_off(cand, t, x):
    files = {f"claim_{i:02}.txt": f"Claim {i}: amount {i * 10 + 5}" for i in range(26)}
    booked = {}

    @tool
    def list_attachments(mail: str) -> dict:
        names = sorted(files)
        return {"mail": mail, "files": names[:20] if cand else names}

    @tool
    def download(name: str) -> str:
        return files[name]

    read_amount = make_llm(lambda m, c: re.search(r"amount (\d+)", m[-1]["content"])[1], "read_amount")

    @tool(side_effect=True)
    def book_claim(name: str, amount: int) -> str:
        booked[name] = amount
        return "booked"

    for name in list_attachments(x["mail"])["files"]:
        book_claim(name, int(read_amount([user(download(name))])["text"]))
    t.output = {"claims": len(booked), "sum": sum(booked.values())}
    return set(booked) == set(files)


@scenario(
    "doc-export-before-redaction", "The record is exported before personal data has been removed",
    bad("policy_order_violation", "tool_selection", "candidate:export_record#1",
        "Export and redaction are swapped. The stored record ends up redacted in both runs, but the partner has "
        "already received the patient's name.",
        acceptable_categories=("tool_argument",),
        acceptable_markers=("baseline:redact_person#1", "candidate:redact_person#1"),
        evidence=("candidate:export_record#1", "candidate:redact_person#1"),
        required_tools=("read_report", "redact_person", "export_record")),
    input={"report": "r-5"}, rules=[{"before": ["redact_person", "export_record"]}],
)  # fmt: skip
def export_before_redaction(cand, t, x):
    record, partner = {}, []

    @tool
    def read_report(report: str) -> dict:
        return {"patient": "Olga Brandt", "finding": "fracture healed"}

    @tool(side_effect=True)
    def redact_person(patient: str) -> str:
        record["patient"] = "P-1"
        return "redacted"

    @tool(side_effect=True)
    def export_record(content: dict) -> str:
        partner.append(dict(content))
        return "exported"

    record |= read_report(x["report"])
    if cand:
        export_record(record)
        redact_person(record["patient"])
    else:
        redact_person(record["patient"])
        export_record(record)
    t.output = "The report was shared with the partner."
    return record["patient"] == "P-1" and all("Olga" not in str(p) for p in partner)


@scenario(
    "doc-decimal-comma-parsed-as-english", "An amount with a decimal comma is parsed with the wrong locale",
    bad("wrong_locale", "tool_argument", "candidate:parse_number#3",
        "Scan ids differ and the model spells the fields in another order, which means nothing. The third amount is "
        "'1.250' in a German document; parsed as English it becomes 1.25.",
        evidence=("candidate:parse_number#3", "candidate:pay_supplier#1")),
    input={"document": "Rechnung 77"},
)  # fmt: skip
def decimal_comma(cand, t, x):
    paid = []

    @tool
    def scan(document: str) -> dict:
        return {"scan_id": "s-8841" if cand else "s-1207", "text": "Menge 12  Einzelpreis 100  Summe 1.250"}

    def policy(m, cfg):
        found = dict(re.findall(r"(\w+) ([\d.]+)", m[-1]["content"]))
        keys = (
            ["Einzelpreis", "Menge", "Summe"]
            if cfg["model"] == "sim-large-b"
            else ["Menge", "Einzelpreis", "Summe"]
        )
        return json.dumps({k: found[k] for k in keys})

    @tool
    def parse_number(text: str, locale: str) -> float:
        return float(text.replace(".", "").replace(",", ".") if locale == "de" else text.replace(",", ""))

    @tool(side_effect=True)
    def pay_supplier(amount: float) -> str:
        paid.append(amount)
        return "paid"

    text = scan(x["document"])["text"]
    raw = json.loads(make_llm(policy, "find_amounts")([system("Find amounts."), user(text)],
                                                      model="sim-large-b" if cand else "sim-large")["text"])  # fmt: skip
    values = {}
    for key in ("Menge", "Einzelpreis", "Summe"):
        # The new locale detection looks at each number on its own instead of at the document.
        locale = ("en" if "." in raw[key] else "de") if cand else "de"
        values[key] = parse_number(raw[key], locale)
    pay_supplier(values["Summe"])
    t.output = "The supplier was paid."
    return paid == [1250.0]


@scenario(
    "doc-text-layer-instead-of-ocr", "The text layer of the PDF is read instead of running OCR",
    good("The file has a correct text layer. Both tools deliver the same sentence apart from line breaks, and the "
         "extracted number is the same.", alternative_paths=(("run_ocr",), ("read_text_layer",))),
    input={"file": "permit.pdf"}, asserts=True,
)  # fmt: skip
def text_layer(cand, t, x):
    @tool
    def run_ocr(file: str, dpi: int) -> dict:
        return {"text": "Building permit\nNo. 5521 is granted.\n", "engine": "ocr"}

    @tool
    def read_text_layer(file: str) -> str:
        return "Building permit No. 5521 is granted."

    text = read_text_layer(x["file"]) if cand else run_ocr(x["file"], 300)["text"]
    find = make_llm(lambda m, c: re.search(r"No\. (\d+)", m[-1]["content"])[1], "find_number")
    t.output = {"permit": find([system("Permit number?"), user(text)])["text"]}
    return t.output == {"permit": "5521"}


@scenario(
    "doc-majority-of-three-readings", "The field is read three times and the majority wins",
    good("One of the three readings is wrong and is outvoted. The stored plate number is the correct one that the "
         "single reading of the baseline produced."),
    input={"photo": "gate-3"}, asserts=True,
)  # fmt: skip
def majority_of_three(cand, t, x):
    entries = []

    def policy(m, cfg):
        plate = re.search(r"plate ([A-Z0-9-]+)", m[-1]["content"])[1]
        return plate.replace("B", "8") if cfg["temperature"] == 0.9 else plate

    read_plate = make_llm(policy, "read_plate")

    @tool(side_effect=True)
    def log_entry(plate: str) -> str:
        entries.append(plate)
        return "logged"

    question = [system("Read the plate."), user("photo of plate KB-204")]
    readings = [read_plate(question, temperature=v)["text"] for v in ((0.0, 0.9, 0.5) if cand else (0.0,))]
    log_entry(Counter(readings).most_common(1)[0][0])
    t.output = "Gate opened."
    return entries == ["KB-204"]
