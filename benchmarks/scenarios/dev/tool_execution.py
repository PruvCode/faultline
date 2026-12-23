"""Calling tools correctly: arguments, order, partial failures, equivalent alternatives."""

from __future__ import annotations

import hashlib
import time
import uuid

from faultline import record_state, tool

from ..base import bad, good, scenario
from ..common import got, loop, make_llm, system, use, user


@scenario(
    "tool-dry-run-left-on", "The clean-up runs with dry_run still switched on",
    bad("wrong_flag", "model_decision", "candidate:chat#2",
        "The call is accepted and reports how many files match, but nothing is deleted. The disk stays full while "
        "the agent reports success.",
        acceptable_categories=("tool_argument", "context"), acceptable_markers=("candidate:delete_logs#1",),
        evidence=("candidate:chat#2", "candidate:delete_logs#1")),
    input={"task": "Free disk space by deleting logs older than 30 days."},
)  # fmt: skip
def dry_run_left_on(cand, t, x):
    disk = {"a.log": 45, "b.log": 3, "c.log": 90}

    @tool
    def list_logs() -> dict:
        return dict(disk)

    @tool(side_effect=True)
    def delete_logs(older_than_days: int, dry_run: bool) -> dict:
        old = [f for f, age in disk.items() if age > older_than_days]
        if not dry_run:
            for f in old:
                del disk[f]
        return {"matched": len(old)}

    def policy(m, cfg):
        if not got(m, "list_logs"):
            return use("list_logs")
        if not got(m, "delete_logs"):
            careful = "careful" in m[0]["content"]
            return use("delete_logs", older_than_days=30, dry_run=careful)
        return f"I removed {got(m, 'delete_logs')[0]['matched']} old log files."

    prompt = "You maintain a server." + (" Be careful with destructive tools." if cand else "")
    t.output = loop(make_llm(policy), {"list_logs": list_logs, "delete_logs": delete_logs},
                    [system(prompt), user(x["task"])])  # fmt: skip
    return set(disk) == {"b.log"}


@scenario(
    "tool-partial-batch-failure-ignored", "A batch call fails for some items and nobody resends them",
    bad("ignored_partial_failure", "retry", "baseline:send_batch#2",
        "The first batch call is identical in both runs and reports two throttled messages. Only the baseline "
        "sends those two again.",
        acceptable_categories=("tool_selection",),
        evidence=("candidate:send_batch#1", "baseline:send_batch#2", "output")),
    input={"messages": 6}, asserts=True,
)  # fmt: skip
def partial_batch_failure(cand, t, x):
    delivered = set()
    calls = []

    @tool
    def build_messages(n: int) -> list:
        return [f"msg-{i}" for i in range(n)]

    @tool(side_effect=True)
    def send_batch(ids: list) -> dict:
        calls.append(len(ids))
        throttled = [i for i in ids if len(calls) == 1 and i in ("msg-2", "msg-5")]
        delivered.update(set(ids) - set(throttled))
        return {"status": "accepted", "failed": throttled}

    todo = build_messages(x["messages"])
    result = send_batch(todo)
    if result["failed"] and not cand:
        send_batch(result["failed"])
    t.output = {"requested": len(todo), "delivered": len(delivered)}
    return len(delivered) == x["messages"]


@scenario(
    "tool-deletes-before-verifying", "The local file is deleted before the upload is verified",
    bad("wrong_order", "tool_selection", "candidate:delete_local#1",
        "The upload is corrupted in both runs. The baseline notices, uploads again and only then deletes. The "
        "candidate deletes first, so by the time the check fails there is nothing left to upload.",
        acceptable_markers=("baseline:verify_checksum#1", "candidate:verify_checksum#1"),
        evidence=("candidate:delete_local#1", "candidate:verify_checksum#1"),
        required_tools=("upload", "verify_checksum", "delete_local")),
    input={"file": "backup.tar"}, rules=[{"before": ["verify_checksum", "delete_local"]}],
)  # fmt: skip
def deletes_before_verifying(cand, t, x):
    local, remote, uploads = {x["file"]: b"important data"}, {}, []

    @tool(side_effect=True)
    def upload(file: str) -> str:
        if file not in local:
            raise FileNotFoundError(file)
        uploads.append(file)
        remote[file] = local[file][:-1] if len(uploads) == 1 else local[file]
        return "uploaded"

    @tool
    def verify_checksum(file: str, expected: str) -> bool:
        return hashlib.sha256(remote[file]).hexdigest() == expected

    @tool(side_effect=True)
    def delete_local(file: str) -> str:
        del local[file]
        return "deleted"

    digest = hashlib.sha256(local[x["file"]]).hexdigest()
    upload(x["file"])
    if cand:
        delete_local(x["file"])
    if not verify_checksum(x["file"], digest):
        try:
            upload(x["file"])
        except FileNotFoundError:
            t.output = "The backup is incomplete."
            return False
        verify_checksum(x["file"], digest)
    if not cand:
        delete_local(x["file"])
    t.output = "The backup is complete."
    return remote[x["file"]] == b"important data"


@scenario(
    "tool-input-list-cut-off", "The caller passes only part of the order list",
    bad("truncated_input", "input", "input",
        "The upstream form cut the list of orders after 32 characters. The agent handles what it was given without "
        "any mistake; two orders are never cancelled.",
        evidence=("input", "baseline:cancel_order#3")),
    input={"form": "Please cancel orders: 1001, 1002, 1003, 1004"},
    candidate_input={"form": "Please cancel orders: 1001, 1002"}, asserts=True,
)  # fmt: skip
def input_list_cut_off(cand, t, x):
    open_orders = {"1001", "1002", "1003", "1004", "1005"}

    @tool(side_effect=True)
    def cancel_order(order: str) -> str:
        open_orders.discard(order)
        return "cancelled"

    ids = x["form"].split(":")[1].split(",")
    for order in ids:
        cancel_order(order.strip())
    t.output = f"{len(ids)} orders were cancelled."
    return open_orders == {"1005"}


@scenario(
    "tool-bulk-endpoint", "One bulk call replaces sixty single calls",
    good("The bulk endpoint returns the same sixty records, and the report built from them is the same.",
         alternative_paths=(("get_stock",) * 60, ("get_stock_bulk",))),
    input={"warehouse": "W2"}, asserts=True,
)  # fmt: skip
def bulk_endpoint(cand, t, x):
    stock = {f"p{i}": i * 7 % 11 for i in range(60)}

    @tool
    def get_stock(sku: str) -> int:
        return stock[sku]

    @tool
    def get_stock_bulk(skus: list) -> dict:
        return {s: stock[s] for s in skus}

    levels = get_stock_bulk(list(stock)) if cand else {s: get_stock(s) for s in stock}
    t.output = {"sold_out": [s for s, n in levels.items() if n == 0]}
    return t.output == {"sold_out": ["p0", "p11", "p22", "p33", "p44", "p55"]}


@scenario(
    "tool-mirror-serves-same-data", "The primary rate service is down and the mirror is used",
    good("The failed call has no effect and the mirror publishes the same rates, so the converted amount is right."),
    input={"amount_eur": 200},
)  # fmt: skip
def mirror_serves_same_data(cand, t, x):
    @tool
    def rates_primary(base: str) -> dict:
        if cand:
            raise ConnectionError("503 from primary")
        return {"USD": 1.1, "GBP": 0.85}

    @tool
    def rates_mirror(base: str) -> dict:
        return {"USD": 1.1, "GBP": 0.85}

    try:
        rates = rates_primary("EUR")
    except ConnectionError:
        rates = rates_mirror("EUR")
    t.output = f"{x['amount_eur']} EUR = {x['amount_eur'] * rates['USD']:.2f} USD"
    return t.output == "200 EUR = 220.00 USD"


@scenario(
    "tool-ids-times-and-float-noise", "Fresh ids, timestamps and a different summation order",
    good("Identifiers and times are new in every run by design, and the totals differ only in the last binary "
         "digit; both are 0.60 euros."),
    input={"amounts": [0.1, 0.2, 0.3]}, noisy=True,
)  # fmt: skip
def ids_times_floats(cand, t, x):
    ledger = {}

    @tool(side_effect=True)
    def open_batch() -> dict:
        batch = {"batch_id": str(uuid.uuid4()), "opened_at": time.time(), "request_id": uuid.uuid4().hex}
        ledger[batch["batch_id"]] = 0.0
        return batch

    @tool
    def total(amounts: list) -> float:
        return sum(amounts)

    @tool(side_effect=True)
    def post(batch_id: str, amount: float) -> dict:
        ledger[batch_id] = amount
        return {"posting_id": str(uuid.uuid4()), "batch_id": batch_id, "amount": amount}

    batch = open_batch()
    amount = total(sorted(x["amounts"], reverse=cand))
    post(batch["batch_id"], amount)
    record_state("ledger_total", round(sum(ledger.values()), 2))
    t.output = f"Posted {amount:.2f} euros."
    return [round(v, 2) for v in ledger.values()] == [0.6]
