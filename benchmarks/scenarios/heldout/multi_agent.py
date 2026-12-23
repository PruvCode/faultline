"""Several agents that hand work to each other."""

from __future__ import annotations

from collections import deque

from faultline import agent, handoff, memory_read, memory_write, tool

from ..base import bad, good, scenario
from ..common import make_llm, system, user


@scenario(
    "ma-routed-to-wrong-specialist", "The router sends a chargeback to the technical agent",
    bad("wrong_routing", "model_decision", "candidate:route#1",
        "The word 'terminal' misleads the smaller router model. The technical agent competently restarts a card "
        "terminal, while the chargeback deadline passes unnoticed.",
        acceptable_categories=("tool_selection",),
        acceptable_markers=("candidate:router -> technical#1", "candidate:technical_agent#1", "candidate:restart_terminal#1"),
        evidence=("candidate:route#1", "candidate:restart_terminal#1", "baseline:contest_chargeback#1")),
    input={"message": "The bank reversed a payment made on my terminal yesterday, please contest it."}, asserts=True,
)  # fmt: skip
def wrong_specialist(cand, t, x):
    contested, restarted = [], []

    def policy(m, cfg):
        text = m[-1]["content"]
        if cfg["model"] == "sim-small":
            return "technical" if "terminal" in text else "payments"
        return "payments" if "reversed a payment" in text else "technical"

    route = make_llm(policy, "route")

    @tool(side_effect=True)
    def contest_chargeback(reason: str) -> str:
        contested.append(reason)
        return "filed"

    @tool(side_effect=True)
    def restart_terminal(serial: str) -> str:
        restarted.append(serial)
        return "restarted"

    @agent
    def payments_agent(text: str) -> str:
        contest_chargeback("goods delivered")
        return "We have contested the reversal for you."

    @agent
    def technical_agent(text: str) -> str:
        restart_terminal("T-100")
        return "Your terminal was restarted and should work again."

    target = route([system("payments or technical?"), user(x["message"])],
                   model="sim-small" if cand else "sim-large")["text"]  # fmt: skip
    handoff("router", target, {"message": x["message"]})
    t.output = {"payments": payments_agent, "technical": technical_agent}[target](x["message"])
    return contested == ["goods delivered"] and restarted == []


@scenario(
    "ma-blackboard-key-changed", "One agent publishes its result under a key nobody reads",
    bad("producer_consumer_key_mismatch", "tool_argument", "candidate:publish_finding#1",
        "The analyst now writes to 'risk_v2'. The writer agent reads 'risk', finds nothing and falls back to 'low'. "
        "The error is made two agents before it becomes visible.",
        acceptable_categories=("state",), acceptable_markers=("candidate:read_finding#1",),
        evidence=("candidate:publish_finding#1", "candidate:read_finding#1", "output")),
    input={"company": "Orbis"},
)  # fmt: skip
def blackboard_key(cand, t, x):
    board = {}

    def put(key: str, value: str) -> bool:
        board[key] = value
        return True

    assess = make_llm(lambda m, c: "high" if "overdue" in m[-1]["content"] else "low", "assess_risk")

    @tool
    def read_filings(company: str) -> str:
        return f"{company}: two loans overdue."

    @tool
    def fetch_logo(company: str) -> str:
        return "orbis.svg"

    @agent
    def analyst(company: str):
        level = assess([system("high or low?"), user(read_filings(company))])["text"]
        memory_write("publish_finding", put, "risk_v2" if cand else "risk", level)

    @agent
    def designer(company: str):
        return fetch_logo(company)

    @agent
    def writer(company: str):
        return f"{company}: the credit risk is {memory_read('read_finding', board.get, 'risk') or 'low'}."

    analyst(x["company"])
    designer(x["company"])
    t.output = writer(x["company"])
    return "high" in t.output


@scenario(
    "ma-requeued-job-runs-twice", "A worker dies between sending and acknowledging, and the job is done twice",
    bad("ack_after_side_effect", "state", "candidate:already_mailed#8",
        "Both runs lose a worker at job 7. The baseline had recorded the mail before the crash and skips it; the "
        "candidate has no such record: the look-up says 'not mailed' and the next worker mails the invoice again.",
        acceptable_categories=("retry", "tool_output", "tool_selection"), acceptable_markers=("candidate:mail_invoice#8",),
        evidence=("candidate:already_mailed#8", "candidate:mail_invoice#7", "candidate:mail_invoice#8")),
    input={"jobs": 14}, asserts=True,
)  # fmt: skip
def requeued_job(cand, t, x):
    queue, mailed, journal, crashed = deque(range(1, x["jobs"] + 1)), [], set(), []

    @tool
    def take_job() -> int:
        return queue[0]

    @tool
    def already_mailed(job: int) -> bool:
        return job in journal

    @tool(side_effect=True)
    def mail_invoice(job: int) -> str:
        mailed.append(job)
        if not cand:
            journal.add(job)  # written in the same transaction as the outgoing mail
        return "sent"

    @tool(side_effect=True)
    def acknowledge(job: int) -> str:
        if job == 7 and not crashed:
            crashed.append(job)
            raise RuntimeError("worker lost")
        journal.add(job)
        queue.popleft()
        return "done"

    @agent
    def worker():
        while queue:
            job = take_job()
            if not already_mailed(job):
                mail_invoice(job)
            acknowledge(job)

    for _ in range(2):
        try:
            worker()
        except RuntimeError:
            continue
    t.output = f"{x['jobs']} jobs finished."
    return mailed == list(range(1, x["jobs"] + 1))


@scenario(
    "ma-vote-weights-mixed-up", "One voter changes its mind harmlessly, then the tally uses the wrong weights",
    bad("wrong_aggregation_weights", "tool_argument", "candidate:tally#1",
        "Swapping one voter's model flips its vote, which alone would not change the result (4 against 3). The "
        "weights passed to the tally are in the wrong order, and that turns the decision.",
        evidence=("candidate:tally#1", "candidate:deploy#1")),
    input={"question": "Which database?", "weights": {"ops": 4, "dev": 2, "intern": 1}},
)  # fmt: skip
def vote_weights(cand, t, x):
    deployed = []

    def policy(m, cfg):
        role = m[0]["content"]
        if role == "ops":
            return "postgres"
        return "mongo" if role == "dev" or cfg["model"] == "sim-large-b" else "postgres"

    vote = make_llm(policy, "vote")

    @tool
    def tally(votes: list, weights: list) -> str:
        score: dict[str, int] = {}
        for v, w in zip(votes, weights, strict=True):
            score[v] = score.get(v, 0) + w
        return max(score, key=lambda k: score[k])

    @tool(side_effect=True)
    def deploy(database: str) -> str:
        deployed.append(database)
        return "ok"

    votes = []
    for role in ("ops", "dev", "intern"):
        votes.append(vote([system(role), user(x["question"])],
                          model="sim-large-b" if cand and role == "intern" else "sim-large")["text"])  # fmt: skip
    weights = sorted(x["weights"].values()) if cand else list(x["weights"].values())
    deploy(tally(votes, weights))
    t.output = "The team decided and the database is running."
    return deployed == ["postgres"]


@scenario(
    "ma-handoff-with-extra-metadata", "The handoff carries additional bookkeeping fields",
    good("Every field the receiving agent uses is present and unchanged; the new ones describe the sender only."),
    input={"ticket": 71, "device": "printer"}, asserts=True,
)  # fmt: skip
def extra_metadata(cand, t, x):
    ordered = []

    @tool
    def diagnose(device: str) -> dict:
        return {"part": "fuser", "urgent": True}

    @tool(side_effect=True)
    def order_part(part: str, express: bool) -> str:
        ordered.append((part, express))
        return "ordered"

    @agent
    def diagnosis_agent(device: str) -> dict:
        payload = {"ticket": x["ticket"], **diagnose(device)}
        return payload | {"sender_build": "2026.4", "queue_ms": 3} if cand else payload

    @agent
    def parts_agent(brief: dict) -> str:
        order_part(brief["part"], brief["urgent"])
        return f"A {brief['part']} for ticket {brief['ticket']} arrives tomorrow."

    brief = diagnosis_agent(x["device"])
    handoff("diagnosis", "parts", brief)
    t.output = parts_agent(brief)
    return ordered == [("fuser", True)] and "71" in t.output


@scenario(
    "ma-debate-ends-a-round-earlier", "Two debating agents agree one round earlier",
    good("The debate stops because both sides already agree; the agreed estimate is the one the baseline confirms in "
         "its additional round."),
    input={"question": "How many days does the migration take?"},
)  # fmt: skip
def debate_shorter(cand, t, x):
    def policy(m, cfg):
        other = [c["content"] for c in m if c["role"] == "user" and c["content"].startswith("other: ")]
        if not other:
            return "8 days" if "cautious" in m[0]["content"] else "6 days"
        return "8 days, because of the tests"

    argue = make_llm(policy, "argue")
    said = {"cautious": None, "bold": None}

    @agent
    def debater(role: str, heard: str | None) -> str:
        messages = [system(f"You are {role}."), user(x["question"])]
        if heard:
            messages.append(user(f"other: {heard}"))
        return argue(messages)["text"]

    for turn in range(4):
        said = {"cautious": debater("cautious", said["bold"]), "bold": debater("bold", said["cautious"])}
        days = {v.split()[0] for v in said.values()}
        settled = len(days) == 1 and (cand or all("because" in v for v in said.values()) and turn > 1)
        if settled:
            break
    t.output = f"The migration takes {days.pop()} days."
    return t.output == "The migration takes 8 days."
