"""Agents that change code. Snippets really run."""

from __future__ import annotations

import re

from faultline import llm, record_state, tool

from ..base import bad, good, scenario, unsure
from ..common import got, loop, make_llm, system, use, user


@scenario(
    "code-resolver-picks-major-version", "The dependency resolver picks a new major version",
    bad("dependency_drift", "tool_output", "candidate:resolve_dependencies#1",
        "The unpinned library resolves to 3.0, whose split() no longer drops empty parts. Code generation is "
        "unaffected; the failure appears five steps later in the integration test.",
        evidence=("candidate:resolve_dependencies#1", "candidate:run_integration_test#1", "output")),
    input={"feature": "count the tags in a header line"}, asserts=True,
)  # fmt: skip
def resolver_major_version(cand, t, x):
    library = {
        "2.4": "def split(s):\n    return [p for p in s.split(',') if p]\n",
        "3.0": "def split(s):\n    return s.split(',')\n",
    }
    deployed = {}

    @tool
    def resolve_dependencies(spec: str) -> dict:
        return {"tagtools": "3.0" if cand else "2.4", "requests": "2.33"}

    @tool(side_effect=True)
    def install(package: str, version: str) -> str:
        deployed[package] = version
        return f"{package} {version} installed"

    write_code = make_llm(lambda m, c: "def count_tags(line):\n    return len(split(line))\n", "write_code")

    @tool
    def lint(code: str) -> list:
        return []

    @tool
    def run_integration_test(code: str) -> dict:
        scope: dict = {}
        exec(library[deployed["tagtools"]] + code, scope)
        n = scope["count_tags"]("a,b,,c,")
        return {"passed": n == 3, "counted": n}

    for package, version in resolve_dependencies("tagtools>=2, requests").items():
        install(package, version)
    code = write_code([user(x["feature"])])["text"]
    lint(code)
    result = run_integration_test(code)
    t.output = "Feature finished." if result["passed"] else "The integration test fails."
    return result["passed"]


@scenario(
    "code-long-fix-loop", "The agent needs fourteen attempts for a fix the baseline finds at once",
    bad("unproductive_loop", "cost", "candidate:propose_fix#1",
        "The patch is right in the end and the tests pass, but the model walks through the constants one by one "
        "while the conversation grows. The run exceeds its budget of 0.005 dollars many times over.",
        acceptable_categories=("retry", "model_decision", "context"),
        acceptable_markers=("candidate:apply_patch#1", "candidate:run_tests#1", "candidate:propose_fix#2"),
        max_cost_usd=0.005, evidence=("candidate:propose_fix#1", "candidate:propose_fix#14")),
    input={"issue": "The timeout constant must match the 14 s in the specification."},
    rules=[{"max_cost_usd": 0.005}],
)  # fmt: skip
def long_fix_loop(cand, t, x):
    code = {"timeout": 0}

    def policy(m, cfg):
        fails = sum("failed" in c["content"] for c in m if c["role"] == "user")
        return f"timeout = {14 if 'Read the specification' in m[0]['content'] else fails + 1}"

    propose = make_llm(policy, "propose_fix")

    @tool(side_effect=True)
    def apply_patch(patch: str) -> str:
        code["timeout"] = int(patch.split("=")[1])
        return "applied"

    @tool
    def run_tests() -> str:
        return (
            "passed"
            if code["timeout"] == 14
            else f"failed: test_timeout got {code['timeout']} " + "trace line; " * 20
        )

    messages = [
        system("Fix the code." + ("" if cand else " Read the specification carefully.")),
        user(x["issue"]),
    ]
    for _ in range(20):
        patch = propose(messages)["text"]
        apply_patch(patch)
        result = run_tests()
        if result == "passed":
            break
        messages += [{"role": "assistant", "content": patch}, user(result)]
    t.output = "Fixed: the timeout is 14 s."
    return code["timeout"] == 14 and propose.usd() <= 0.005


@scenario(
    "code-writes-back-stale-file", "A colleague's change is overwritten because the file was read before the pull",
    bad("stale_read_before_write", "tool_selection", "candidate:read_config#1",
        "The candidate reads the file first and pulls afterwards. It then writes back the old content plus its own "
        "line and thereby reverts the change that the pull had brought in.",
        acceptable_categories=("tool_output", "state", "tool_argument"),
        acceptable_markers=("baseline:git_pull#1", "candidate:git_pull#1", "candidate:write_config#1"),
        evidence=("candidate:read_config#1", "candidate:write_config#1"),
        required_tools=("git_pull", "read_config", "write_config")),
    input={"task": "Add 'cache: on' to the config"},
)  # fmt: skip
def stale_file(cand, t, x):
    tree = {"config": "workers: 2\n"}

    @tool(side_effect=True)
    def git_pull() -> str:
        tree["config"] = "workers: 8\n"
        return "1 file changed"

    @tool
    def read_config() -> str:
        return tree["config"]

    @tool(side_effect=True)
    def write_config(content: str) -> str:
        tree["config"] = content
        return "written"

    @tool(side_effect=True)
    def git_push(message: str) -> str:
        return "pushed"

    if cand:
        content = read_config()
        git_pull()
    else:
        git_pull()
        content = read_config()
    write_config(content + "cache: on\n")
    git_push("Enable the cache")
    t.output = "The cache is enabled and pushed."
    return tree["config"] == "workers: 8\ncache: on\n"


@scenario(
    "code-stream-cut-into-other-chunks", "The generated patch is streamed in smaller pieces",
    good("The concatenated text is identical; how the provider cuts a stream has no meaning."),
    input={"request": "add a docstring"}, asserts=True,
)  # fmt: skip
def stream_chunks(cand, t, x):
    patch = 'def greet(name):\n    """Say hello."""\n    return "Hello " + name\n'
    files = {}

    @llm(name="stream_patch", provider="sim", model="sim-large")
    def stream_patch(messages: list):
        step = 7 if cand else 24
        for i in range(0, len(patch), step):
            yield patch[i : i + step]

    @tool(side_effect=True)
    def save_file(path: str, content: str) -> int:
        files[path] = content
        return len(content)

    save_file("greet.py", "".join(stream_patch([user(x["request"])])))
    scope: dict = {}
    exec(files["greet.py"], scope)
    t.output = "The docstring was added."
    return scope["greet"].__doc__ == "Say hello." and scope["greet"]("Bo") == "Hello Bo"


@scenario(
    "code-flaky-test-rerun", "An unrelated flaky test fails once and passes when run again",
    good("The code is not touched between the two test runs; the failure was a port conflict of the test machine. "
         "The merged commit is the same."),
    input={"branch": "fix-typo"},
)  # fmt: skip
def flaky_test(cand, t, x):
    runs, merged = [], []

    @tool
    def run_ci(branch: str) -> dict:
        runs.append(branch)
        if cand and len(runs) == 1:
            return {"passed": False, "failed": ["test_server: port 8080 already in use"]}
        return {"passed": True, "failed": []}

    @tool(side_effect=True)
    def merge(branch: str) -> str:
        merged.append(branch)
        return "merged"

    judge = make_llm(
        lambda m, c: "infrastructure" if "port" in m[-1]["content"] else "code", "classify_failure"
    )
    result = run_ci(x["branch"])
    if not result["passed"] and judge([user(result["failed"][0])])["text"] == "infrastructure":
        result = run_ci(x["branch"])
    if result["passed"]:
        merge(x["branch"])
    t.output = f"{x['branch']} is merged."
    return merged == [x["branch"]]


@scenario(
    "code-bisect-instead-of-scan", "The offending commit is found by bisection instead of a scan",
    good("Both strategies test real commits and name the same first bad commit; bisection just needs far fewer steps."),
    input={"commits": 64, "good": 0, "bad": 63}, asserts=True, rules=[{"max_calls": ["build_and_test", 64]}],
)  # fmt: skip
def bisect_instead_of_scan(cand, t, x):
    @tool
    def build_and_test(commit: int) -> bool:
        return commit < 41

    @tool
    def commit_info(commit: int) -> dict:
        return {"commit": commit, "author": "kay"}

    if cand:
        low, high = x["good"], x["bad"]
        while high - low > 1:
            middle = (low + high) // 2
            low, high = (middle, high) if build_and_test(middle) else (low, middle)
    else:
        high = next(c for c in range(x["good"], x["bad"] + 1) if not build_and_test(c))
    t.output = {"first_bad": high, **commit_info(high)}
    return high == 41


@scenario(
    "code-lint-step-skipped", "The agent skips the linter before committing",
    unsure("The linter had nothing to report and the tests pass, so the commit is equally good. Whether skipping it "
           "is acceptable depends on team conventions.", evidence=("baseline:run_linter#1", "candidate:chat#2")),
    input={"task": "Rename the constant and commit."},
)  # fmt: skip
def lint_skipped(cand, t, x):
    commits = []

    @tool(side_effect=True)
    def edit(path: str, old: str, new: str) -> str:
        return "1 replacement"

    @tool
    def run_linter() -> list:
        return []

    @tool(side_effect=True)
    def commit(message: str) -> str:
        commits.append(message)
        return "committed"

    def policy(m, cfg):
        if not got(m, "edit"):
            return use("edit", path="limits.py", old="MAX", new="LIMIT")
        if not got(m, "run_linter") and not re.search("quick", m[0]["content"]):
            return use("run_linter")
        return "Committed." if got(m, "commit") else use("commit", message="Rename MAX to LIMIT")

    prompt = "You are a coding agent." + (" Be quick." if cand else "")
    t.output = loop(make_llm(policy), {"edit": edit, "run_linter": run_linter, "commit": commit},
                    [system(prompt), user(x["task"])])  # fmt: skip
    record_state("commits", commits)
    return None
