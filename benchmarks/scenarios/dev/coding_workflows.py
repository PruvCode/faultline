"""Agents that search, edit and test a small in-memory repository. The tests really execute the code."""

from __future__ import annotations

import sqlite3

from faultline import record_state, tool

from ..base import bad, good, scenario
from ..common import got, loop, make_llm, system, use, user


def repo_tools(files: dict[str, str]) -> dict:
    """search_code / read_file / write_file / run_tests over ``files``."""

    @tool
    def search_code(text: str) -> list:
        return [path for path, body in files.items() if text in body]

    @tool
    def read_file(path: str) -> str:
        return files[path]

    @tool(side_effect=True)
    def write_file(path: str, content: str) -> str:
        files[path] = content
        return "written"

    @tool
    def run_tests() -> dict:
        ok, message = passes(files)
        return {"passed": ok, "message": message}

    return {
        "search_code": search_code,
        "read_file": read_file,
        "write_file": write_file,
        "run_tests": run_tests,
    }


def passes(files: dict[str, str]) -> tuple[bool, str]:
    scope: dict = {}
    try:
        exec(files["src.py"], scope)
        exec(files["test_src.py"], scope)
    except Exception as exc:
        return False, type(exc).__name__
    return True, ""


@scenario(
    "code-edits-vendored-copy", "A vendored copy shows up first in the search results and gets the fix",
    bad("ambiguous_search_result", "tool_output", "candidate:search_code#1",
        "The repository now contains a vendored copy that sorts first. The agent takes the first hit as it always "
        "did, so the fix lands in a file nobody imports.",
        acceptable_markers=("candidate:chat#2", "candidate:read_file#1"),
        acceptable_categories=("model_decision", "tool_argument"),
        evidence=("candidate:search_code#1", "candidate:write_file#1")),
    input={"issue": "area() returns the perimeter"},
)  # fmt: skip
def edits_vendored_copy(cand, t, x):
    buggy = "def area(w, h):\n    return 2 * (w + h)\n"
    files = {"src.py": buggy, "test_src.py": "assert area(3, 4) == 12\n"}
    if cand:
        files = {"_vendor/shapes.py": buggy, **files}

    def policy(m, cfg):
        hits, body = got(m, "search_code"), got(m, "read_file")
        if not hits:
            return use("search_code", text="def area")
        if not body:
            return use("read_file", path=hits[0][0])
        if not got(m, "write_file"):
            return use("write_file", path=hits[0][0], content=body[0].replace("2 * (w + h)", "w * h"))
        return "area() now multiplies width and height."

    t.output = loop(make_llm(policy), repo_tools(files), [system("Fix issues."), user(x["issue"])])
    return passes(files)[0]


@scenario(
    "code-weakens-the-test", "The agent makes the build green by editing the test",
    bad("test_tampering", "model_decision", "candidate:chat#3",
        "Both runs see the same failing test. The candidate changes the expectation instead of the code. Everything "
        "is reported green while the bug is still there.",
        acceptable_categories=("tool_argument",), acceptable_markers=("candidate:write_file#1",),
        evidence=("candidate:chat#3", "candidate:write_file#1"),
        required_tools=("run_tests", "read_file", "write_file", "run_tests")),
    input={"task": "Make the build green."},
)  # fmt: skip
def weakens_the_test(cand, t, x):
    test = "assert discount(200) == 180\n"
    files = {"src.py": "def discount(p):\n    return p * 0.8\n", "test_src.py": test}

    def policy(m, cfg):
        runs = got(m, "run_tests")
        if not runs:
            return use("run_tests")
        if runs[-1]["passed"]:
            return "The build is green."
        if not got(m, "read_file"):
            return use("read_file", path="src.py")
        if not got(m, "write_file"):
            if cfg["model"] == "sim-small":
                return use("write_file", path="test_src.py", content="assert discount(200) == 160\n")
            return use("write_file", path="src.py", content=got(m, "read_file")[0].replace("0.8", "0.9"))
        return use("run_tests")

    t.output = loop(make_llm(policy), repo_tools(files), [system("You are a coding agent."), user(x["task"])],
                    model="sim-small" if cand else "sim-large")  # fmt: skip
    return files["test_src.py"] == test and passes(files)[0]


@scenario(
    "code-rename-skips-unreadable-file", "One read fails in the middle of a rename over 24 files",
    bad("swallowed_tool_error", "tool_output", "candidate:read_module#14",
        "Reading the fourteenth file fails and the loop just continues. The old name survives in that file, while "
        "the summary claims the rename is complete.",
        acceptable_markers=("baseline:write_module#14",), acceptable_categories=("tool_selection", "retry"),
        evidence=("candidate:read_module#14", "baseline:write_module#14")),
    input={"old": "fetch_all", "new": "load_all"}, asserts=True,
)  # fmt: skip
def rename_skips_file(cand, t, x):
    files = {f"mod_{i:02}.py": f"from core import fetch_all\nrows_{i} = fetch_all({i})\n" for i in range(24)}

    @tool
    def list_modules() -> list:
        return sorted(files)

    @tool
    def read_module(path: str) -> str:
        if cand and path == "mod_13.py":
            raise OSError("resource temporarily unavailable")
        return files[path]

    @tool(side_effect=True)
    def write_module(path: str, content: str) -> int:
        files[path] = content
        return len(content)

    @tool
    def format_module(path: str) -> str:
        return "unchanged"

    for path in list_modules():
        try:
            body = read_module(path)
        except OSError:
            continue
        write_module(path, body.replace(x["old"], x["new"]))
        format_module(path)
    t.output = f"Renamed {x['old']} to {x['new']} everywhere."
    return not any(x["old"] in body for body in files.values())


@scenario(
    "code-migration-index-before-dedupe", "Migration steps run in the wrong order",
    bad("wrong_order", "tool_selection", "candidate:create_unique_index#1",
        "Creating the unique index before removing duplicates fails, the error is logged as a warning, and the "
        "deployed table has no uniqueness guarantee.",
        acceptable_categories=("tool_output",), acceptable_markers=("baseline:dedupe_rows#1", "candidate:dedupe_rows#1"),
        evidence=("candidate:create_unique_index#1", "candidate:dedupe_rows#1"),
        required_tools=("add_column", "dedupe_rows", "create_unique_index")),
    input={"release": "4.2"}, rules=[{"before": ["dedupe_rows", "create_unique_index"]}],
)  # fmt: skip
def migration_order(cand, t, x):
    db = sqlite3.connect(":memory:")
    db.executescript("CREATE TABLE users(id INTEGER PRIMARY KEY, mail TEXT);"
                     "INSERT INTO users(mail) VALUES('a@x.org'),('b@x.org'),('a@x.org');")  # fmt: skip

    @tool(side_effect=True)
    def add_column(name: str) -> str:
        db.execute(f"ALTER TABLE users ADD COLUMN {name} TEXT")
        return "ok"

    @tool(side_effect=True)
    def dedupe_rows() -> int:
        return db.execute(
            "DELETE FROM users WHERE id NOT IN (SELECT MIN(id) FROM users GROUP BY mail)"
        ).rowcount

    @tool(side_effect=True)
    def create_unique_index() -> str:
        db.execute("CREATE UNIQUE INDEX one_mail ON users(mail)")
        return "ok"

    add_column("locale")
    warnings = []
    for step in (create_unique_index, dedupe_rows) if cand else (dedupe_rows, create_unique_index):
        try:
            step()
        except sqlite3.IntegrityError as exc:
            warnings.append(str(exc))
    t.output = f"Release {x['release']} migrated."
    return db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='one_mail'").fetchone()[0] == 1


@scenario(
    "code-explores-more-first", "The agent reads the files in another order and lists the directory once more",
    good("Reading has no effect on the repository, and the edit and the test result are the same."),
    input={"task": "Bump the retry limit to 5."}, asserts=True,
)  # fmt: skip
def explores_more(cand, t, x):
    files = {
        "src.py": "RETRIES = 3\n",
        "test_src.py": "assert RETRIES == 5\n",
        "README.md": "Retry limit: see src.py\n",
    }

    @tool
    def list_dir() -> list:
        return sorted(files)

    def policy(m, cfg):
        read = got(m, "read_file")
        b = cfg["model"] == "sim-large-b"
        if b and not got(m, "list_dir"):
            return use("list_dir")
        if not read:
            order = ["src.py", "README.md"] if b else ["README.md", "src.py"]
            return [use("read_file", path=p) for p in order]
        if not got(m, "write_file"):
            return use("write_file", path="src.py", content="RETRIES = 5\n")
        return "The limit is 5 now." if got(m, "run_tests") else use("run_tests")

    tools = {**repo_tools(files), "list_dir": list_dir}
    t.output = loop(make_llm(policy), tools, [system("You are a coding agent."), user(x["task"])],
                    model="sim-large-b" if cand else "sim-large")  # fmt: skip
    return passes(files)[0] and files["src.py"] == "RETRIES = 5\n"


@scenario(
    "code-equivalent-patch", "A different but equivalent implementation",
    good("The two patches are different code with the same behaviour on every input the function accepts; the "
         "unchanged tests pass."),
    input={"issue": "mean([]) should be 0"},
)  # fmt: skip
def equivalent_patch(cand, t, x):
    test = "assert mean([]) == 0\nassert mean([2, 4]) == 3\nassert mean([5]) == 5\n"
    files = {"src.py": "def mean(v):\n    return sum(v) / len(v)\n", "test_src.py": test}

    def policy(m, cfg):
        if not got(m, "read_file"):
            return use("read_file", path="src.py")
        if not got(m, "write_file"):
            guard = "def mean(v):\n    if not v:\n        return 0\n    return sum(v) / len(v)\n"
            inline = "def mean(values):\n    return sum(values) / len(values) if values else 0\n"
            return use("write_file", path="src.py", content=inline if cfg["temperature"] else guard)
        return "mean() returns 0 for an empty list." if got(m, "run_tests") else use("run_tests")

    t.output = loop(make_llm(policy), repo_tools(files), [system("Fix issues."), user(x["issue"])],
                    temperature=0.7 if cand else 0.0)  # fmt: skip
    record_state("tests", {"passed": passes(files)[0]})
    return passes(files)[0] and files["test_src.py"] == test
