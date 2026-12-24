"""The ``faultline`` command.

Exit codes: 0 success, 1 a regression or failed check was found, 2 usage,
configuration or input error, 3 the check could not be decided.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import BaseModel
from rich.text import Text
from sqlalchemy.exc import SQLAlchemyError

from .. import __version__
from ..core.config import FaultlineConfig, agents_of, find_config, load_agent, load_config
from ..core.errors import ConfigError, FaultlineError, PermissionDeniedError
from ..sdk.runtime import runtime
from ..storage.store import Store, default_home
from . import render
from .render import DIM, console, err_console, safe

app = typer.Typer(
    name="faultline", no_args_is_help=True, rich_markup_mode=None, pretty_exceptions_enable=False,
    help="Find where your AI agent went wrong. Everything runs on this machine.",
)  # fmt: skip


@dataclass
class State:
    config_path: Path | None = None
    home: Path | None = None
    project: str | None = None
    json: bool = False
    offline: bool = False
    _cfg: FaultlineConfig | None = None
    _stores: list[Store] = field(default_factory=list)

    @property
    def cfg(self) -> FaultlineConfig:
        if self._cfg is None:
            self._cfg = load_config(self.config_path)
            env = os.environ.get("FAULTLINE_HOME")
            home = self.home or (self._cfg.root / self._cfg.home if self._cfg.home and not env else None)
            self.home = home
            runtime.use_file = False  # this command may have been given another file
            runtime.configure(
                home=home, project=self.project or os.environ.get("FAULTLINE_PROJECT") or self._cfg.project,
                policy=self._cfg.capture, pricing=self._cfg.pricing,
            )  # fmt: skip
        return self._cfg

    @property
    def store(self) -> Store:
        _ = self.cfg
        return runtime.store


state = State()
Json = Annotated[bool, typer.Option("--json", help="Print machine-readable JSON.")]
Ref = Annotated[str, typer.Argument(help="Trace id, unique id prefix, label or name.")]


@app.callback()
def _global(
    config: Annotated[
        Path | None, typer.Option(help="Configuration file (default: nearest faultline.yaml).")
    ] = None,
    home: Annotated[Path | None, typer.Option(help="Data directory (default: nearest .faultline).")] = None,
    project: Annotated[str | None, typer.Option(help="Project to read and write.")] = None,
    offline: Annotated[
        bool, typer.Option("--offline", help="Refuse anything that could use the network.")
    ] = False,
) -> None:
    state.__init__(config, home, project, False, offline)  # type: ignore[misc]


def emit(data: Any) -> None:
    if isinstance(data, BaseModel):
        data = data.model_dump(mode="json")
    # Plain print: JSON must not be wrapped or coloured.
    print(json.dumps(data, indent=2, ensure_ascii=False, default=lambda o: o.model_dump(mode="json")))


def pairs(items: list[str] | None, what: str) -> dict[str, Any]:
    """name=value options. Values are JSON if they parse, else strings."""
    out: dict[str, Any] = {}
    for item in items or []:
        k, eq, v = item.partition("=")
        if not eq or not k:
            raise ConfigError(f"{what} must look like name=value, not {item!r}.")
        try:
            out[k] = json.loads(v)
        except ValueError:
            out[k] = v
    return out


def settings(cfg: Any, agent: str, items: list[str] | None) -> dict[str, Any]:
    """--set options, checked against the variables the agent declares, if any."""
    out = pairs(items, "--set")
    registered = agents_of(cfg).get(agent)
    declared = registered.variables if registered else {}
    for name, value in out.items() if declared else ():
        if name not in declared:
            raise ConfigError(
                f"{agent!r} has no variable {name!r}.", hint=f"It declares: {', '.join(declared)}"
            )
        choices = declared[name].choices
        if choices is not None and value not in choices:
            raise ConfigError(f"{name} must be one of: {', '.join(map(str, choices))}.")
    return out


def rules_from(path: Path | None, inline: list[str] | None = None) -> list[Any]:
    import yaml

    rules: list[Any] = []
    if path:
        try:
            data = yaml.safe_load(path.read_text())
        except (OSError, yaml.YAMLError) as e:
            raise ConfigError(f"Cannot read rules from {path}: {e}") from e
        rules += data.get("rules", []) if isinstance(data, dict) else data or []
    for r in inline or []:
        try:
            rules.append(yaml.safe_load(r))
        except yaml.YAMLError as e:
            raise ConfigError(f"Cannot read the rule {r!r}: {e}") from e
    return rules


# -- setup ---------------------------------------------------------------------------

TEMPLATE = """# FAULTLINE configuration. Reference: docs/configuration.md
version: 1
project: {project}

# Agents that replay and tests may run: a function agent(input, config) -> output.
agents: {{}}
#   support:
#     target: my_app.agents:support_agent
#     variables:
#       prompt: {{default: v1, choices: [v1, v2]}}

# US dollars per million tokens. Without prices, costs are shown as not reported.
pricing: {{}}
#   my-model: {{input: 1.0, output: 4.0}}

retention:
  keep_last: 5000
"""


@app.command()
def init(
    directory: Annotated[Path, typer.Argument(help="Project directory.")] = Path("."),
    ci: Annotated[bool, typer.Option("--ci", help="Also write a GitHub Actions workflow.")] = False,
) -> None:
    """Create faultline.yaml and a local data directory."""
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "faultline.yaml"
    if target.exists():
        console.print(f"{target} already exists; left unchanged.")
    else:
        target.write_text(TEMPLATE.format(project=json.dumps(directory.resolve().name)))
        console.print(f"Wrote {target}")
    Store(directory / ".faultline").close()
    console.print(f"Data directory: {directory / '.faultline'} (ignored by git)")
    if ci:
        wf = directory / ".github" / "workflows" / "faultline.yml"
        if wf.exists():
            console.print(f"{wf} already exists; left unchanged.")
        else:
            wf.parent.mkdir(parents=True, exist_ok=True)
            wf.write_text(CI_WORKFLOW)
            console.print(f"Wrote {wf}")
    console.print("Next: faultline demo")


CI_WORKFLOW = """name: Agent regression tests
on: [pull_request]
permissions:
  contents: read
jobs:
  faultline:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
      - uses: actions/setup-python@v6
        with:
          python-version: "3.12"
      # FAULTLINE imports your agent, so both go into the same environment.
      - run: pip install -r requirements.txt faultline-ai
      - run: faultline test --junit faultline-results.xml
      - uses: actions/upload-artifact@v6
        if: always()
        with:
          name: faultline-results
          path: faultline-results.xml
"""


@app.command()
def doctor(as_json: Json = False) -> None:
    """Check the installation, storage and configuration."""
    from importlib import metadata, util

    checks: list[tuple[str, str, str]] = []

    def add(name: str, level: str, detail: str) -> None:
        checks.append((name, level, detail))

    ok = sys.version_info >= (3, 12)
    add("python", "ok" if ok else "fail", sys.version.split()[0])
    owners = set(metadata.packages_distributions().get("faultline", []))
    if owners - {"faultline-ai"}:
        add(
            "package",
            "fail",
            "Another distribution also provides the 'faultline' package: "
            + ", ".join(sorted(owners - {"faultline-ai"}))
            + ". Install them in separate environments.",
        )
    else:
        add("package", "ok", f"faultline-ai {__version__}")
    path = find_config() if state.config_path is None else state.config_path
    try:
        cfg = state.cfg
        add("configuration", "ok", str(path) if path else "none found; using defaults")
        for name in cfg.agents:
            try:
                load_agent(cfg, name)
                add(f"agent {name}", "ok", cfg.agents[name].target)
            except ConfigError as e:
                add(f"agent {name}", "fail", e.message)
    except ConfigError as e:
        add("configuration", "fail", e.message)
    try:
        store = state.store
        recovered = store.recover()
        s = store.stats()
        add("storage", "ok", f"{store.home} ({s['traces']} traces in project {store.project!r})")
        if recovered:
            add("recovery", "warn", f"closed {len(recovered)} trace(s) left open by processes that died")
        spill = list((store.home / "spill").glob("*.jsonl")) if (store.home / "spill").is_dir() else []
        if spill:
            add(
                "spill",
                "warn",
                f"{len(spill)} file(s) in {store.home / 'spill'} hold events the database refused",
            )
        free = shutil.disk_usage(store.home).free
        add("disk", "ok" if free > 500_000_000 else "warn", f"{free / 1e9:.1f} GB free")
    except (FaultlineError, OSError) as e:
        add("storage", "fail", str(e))
    static = Path(__file__).parent.parent / "api" / "static" / "index.html"
    add(
        "dashboard",
        "ok" if static.exists() else "warn",
        "built" if static.exists() else "not built; run scripts/build_web.sh",
    )
    extras = [
        n
        for n in ("openai", "anthropic", "langgraph", "pydantic_ai", "agents", "mcp", "opentelemetry")
        if util.find_spec(n)
    ]
    add("integrations", "ok", "installed: " + (", ".join(extras) or "none (all optional)"))
    if as_json:
        emit([{"check": n, "status": lv, "detail": d} for n, lv, d in checks])
    else:
        for n, lv, d in checks:
            glyph, style = {"ok": ("\u2713", "green"), "warn": ("!", "yellow"), "fail": ("\u2717", "red")}[lv]
            console.print(Text.assemble((f"{glyph} ", style), (f"{n:<16}", "bold"), safe(d, 400)))
    if any(lv == "fail" for _, lv, _ in checks):
        raise typer.Exit(2)


@app.command()
def demo(
    directory: Annotated[
        Path | None,
        typer.Option(help="Where to write the regression test (default: a new temporary directory)."),
    ] = None,
    quick: Annotated[
        bool, typer.Option("--quick", help="Skip the experiment that fills the dashboard.")
    ] = False,
) -> None:
    """Watch an agent fail, find out why, and turn it into a passing test."""
    from .demo import run_demo

    _ = state.cfg
    run_demo(state.store, directory, quick=quick)


@app.command()
def serve(
    port: Annotated[int, typer.Option(help="Port.", min=1, max=65535)] = 4400,
    host: Annotated[str, typer.Option(help="Address to bind.")] = "127.0.0.1",
    allow_remote: Annotated[
        bool, typer.Option("--allow-remote", help="Permit a non-loopback address. Requires FAULTLINE_TOKEN.")
    ] = False,
    open_browser: Annotated[bool, typer.Option("--open", help="Open the dashboard in a browser.")] = False,
) -> None:
    """Start the dashboard and API on this machine."""
    from ..api.server import run_server

    run_server(
        state.cfg, state.store, host=host, port=port, allow_remote=allow_remote, open_browser=open_browser
    )


# -- recording and reading ------------------------------------------------------------------


@app.command(context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def record(ctx: typer.Context) -> None:
    """Run a command with recording on: faultline record -- python my_agent.py

    Functions decorated with @task or @agent start a trace when none is active."""
    args = list(ctx.args)
    if args and args[0] == "--":
        args = args[1:]
    if not args:
        raise ConfigError("Give a command to run, for example: faultline record -- python my_agent.py")
    store = state.store
    env = {
        **os.environ,
        "FAULTLINE_AUTO_TRACE": "1",
        "FAULTLINE_ENABLED": "1",
        "FAULTLINE_HOME": str(store.home.resolve()),
        "FAULTLINE_PROJECT": store.project,
    }
    since = time.time()
    try:
        code = subprocess.run(args, env=env, check=False).returncode  # noqa: S603 - the user's own command
    except FileNotFoundError:
        raise ConfigError(f"Command not found: {args[0]}") from None
    store.recover()
    rows = store.list_traces(limit=20, since=since).items
    if rows:
        err_console.print(Text(f"\nRecorded {len(rows)} trace(s):", style="bold"))
        err_console.print(render.traces_table(rows))
    else:
        err_console.print(
            "\nNothing was recorded. Decorate an entry point with @faultline.task, or open a trace() block.",
            style="yellow",
        )
    raise typer.Exit(code)


@app.command()
def traces(
    search: Annotated[str | None, typer.Argument(help="Match name, label, id or outcome detail.")] = None,
    limit: Annotated[int, typer.Option("-n", "--limit", min=1, max=500)] = 20,
    status: Annotated[str | None, typer.Option(help="ok, error, running or interrupted.")] = None,
    outcome: Annotated[str | None, typer.Option(help="success, failure or unknown.")] = None,
    tool: Annotated[str | None, typer.Option(help="Only traces that called this tool.")] = None,
    model: Annotated[str | None, typer.Option(help="Only traces that used this model.")] = None,
    cursor: Annotated[str | None, typer.Option(help="Continue from a previous page.")] = None,
    label: Annotated[
        str | None, typer.Option(help="With an exact trace given as SEARCH: set its label.")
    ] = None,
    as_json: Json = False,
) -> None:
    """List recorded executions."""
    for value, allowed, option in (
        (status, ("ok", "error", "running", "interrupted"), "--status"),
        (outcome, ("success", "failure", "unknown"), "--outcome"),
    ):
        if value is not None and value not in allowed:
            raise ConfigError(f"{option} must be one of: {', '.join(allowed)}.")
    store = state.store
    if label is not None:
        if not search:
            raise ConfigError("Name the trace to label.")
        store.set_label(search, label or None)
        search = store.resolve(label or search)
    store.recover()
    page = store.list_traces(
        limit=limit, cursor=cursor, search=search, status=status, outcome=outcome, tool=tool, model=model
    )
    if as_json:
        emit(page)
        return
    if not page.items:
        console.print(
            "No traces match."
            if search or status or outcome or tool or model
            else "No traces yet. Try: faultline demo"
        )
        return
    console.print(render.traces_table(page.items))
    if page.next_cursor:
        console.print(f"\nMore: faultline traces --cursor {page.next_cursor}", style=DIM)


@app.command()
def inspect(
    trace: Ref, as_json: Json = False,
    full: Annotated[bool, typer.Option("--full", help="Do not shorten inputs and outputs.")] = False,
    events: Annotated[bool, typer.Option("--events", help="Print raw events, one JSON object per line.")] = False,
) -> None:  # fmt: skip
    """Show one execution as a tree of steps."""
    store = state.store
    if events:
        for e in store.events(trace):
            print(json.dumps(e.model_dump(mode="json"), ensure_ascii=False))
        return
    b = store.load(trace)
    if as_json:
        emit(b)
        return
    console.print(render.span_tree(b, full=full))
    t = b.trace
    console.print()
    console.print(
        Text.assemble(
            "outcome  ",
            render._outcome(t.outcome.status.value),
            (f"  {safe(t.outcome.detail or '', 200)}", DIM),
        )
    )
    console.print(f"output   {safe(t.output, 2000 if full else 200)}")
    if t.dropped_events:
        console.print(f"! {t.dropped_events} events were dropped while recording", style="yellow")
    for p in b.problems[:10]:
        console.print(f"! {safe(p, 300)}", style="yellow")


@app.command()
def playback(
    trace: Ref, as_json: Json = False,
    speed: Annotated[float, typer.Option(help="Replay in real time at this speed; 0 prints at once.")] = 0.0,
) -> None:  # fmt: skip
    """Step through the recorded events. Runs no code and makes no calls."""
    from ..replay import replay as run_replay

    store = state.store
    result = run_replay(store.load(trace), mode="playback")
    if as_json:
        emit(result.run)
        return
    names: dict[str, str] = {}
    first = previous = None
    for e in store.events(trace):
        first = first if first is not None else e.mono_ns
        if speed > 0 and previous is not None:
            time.sleep(min(5.0, max(0, e.mono_ns - previous) / 1e9 / speed))
        previous = e.mono_ns
        d = e.data
        if e.type == "span.start":
            names[e.span_id or ""] = f"{d.get('kind')} {d.get('name')}"
        what = names.get(e.span_id or "", d.get("name") or "")
        detail = (
            d.get("input")
            if e.type.endswith("start")
            else d.get("error") or d.get("output")
            if e.type.endswith("end")
            else d.get("name")
        )
        console.print(
            Text.assemble(
                (f"{(e.mono_ns - first) / 1e6:>10.1f} ms  ", DIM),
                (f"{e.type.value:<12}", "cyan"),
                f"{safe(what, 40):<34} ",
                (safe(detail, 90) if detail not in (None, {}) else "", DIM),
            )
        )
    console.print()
    console.print(render.replay_run(result.run))


@app.command()
def replay(
    trace: Ref,
    agent: Annotated[str, typer.Option(help="Registered agent to run (see faultline.yaml).")],
    change: Annotated[
        list[str] | None, typer.Option("--set", help="Change a configuration variable: name=value.")
    ] = None,
    override: Annotated[
        list[str] | None, typer.Option("--respond", help="Answer a tool with a fixed value: tool=JSON.")
    ] = None,
    match: Annotated[str, typer.Option(help="strict or canonical.")] = "canonical",
    order: Annotated[str, typer.Option(help="any or sequential.")] = "any",
    ignore: Annotated[
        list[str] | None, typer.Option(help="Extra volatile field, by name or dotted path.")
    ] = None,
    seed: Annotated[int | None, typer.Option(help="Seed for Python's random module.")] = None,
    live: Annotated[
        bool, typer.Option("--live", help="Call real providers and tools. May cost money.")
    ] = False,
    allow_tool: Annotated[list[str] | None, typer.Option(help="Live: tool that may run (glob).")] = None,
    allow_side_effect: Annotated[
        list[str] | None, typer.Option(help="Live: side-effecting tool that may run (glob).")
    ] = None,
    allow_host: Annotated[list[str] | None, typer.Option(help="Live: host that may be contacted.")] = None,
    max_calls: Annotated[int | None, typer.Option(help="Live: call limit.")] = None,
    max_cost_usd: Annotated[
        float | None, typer.Option(help="Live: estimated cost limit in US dollars.")
    ] = None,
    max_seconds: Annotated[float | None, typer.Option(help="Live: time limit.")] = None,
    as_json: Json = False,
) -> None:
    """Run an execution again: from recorded answers, with one thing changed, or live."""
    from ..divergence import compare as run_compare
    from ..replay import MatchPolicy, Permissions
    from ..replay import replay as run_replay

    cfg, store = state.cfg, state.store
    if match not in ("strict", "canonical") or order not in ("any", "sequential"):
        raise ConfigError("--match is strict or canonical; --order is any or sequential.")
    changes, answers = settings(cfg, agent, change), pairs(override, "--respond")
    for name, value in answers.items():
        if isinstance(value, str) and value[:1] in ("{", "[", '"'):
            raise ConfigError(f"--respond {name}: the value looks like JSON but is not valid.")
    permissions = None
    if live:
        if state.offline or cfg.offline:
            raise PermissionDeniedError(
                "Live replay is off in offline mode.",
                hint="Set `offline: false` in faultline.yaml to allow it.",
            )
        base = agents_of(cfg)[agent].live if agent in agents_of(cfg) else None
        if base is None:
            raise PermissionDeniedError(f"Agent {agent!r} has no `live:` section in faultline.yaml.")
        permissions = Permissions(
            tools=(*base.tools, *(allow_tool or ())), side_effects=(*base.side_effects, *(allow_side_effect or ())),
            models=base.models, hosts=(*base.hosts, *(allow_host or ())), max_calls=max_calls or base.max_calls,
            max_cost_usd=max_cost_usd if max_cost_usd is not None else base.max_cost_usd, max_seconds=max_seconds or base.max_seconds,
        )  # fmt: skip
    mode = "live" if live else "counterfactual" if changes or answers else "fixture"
    result = run_replay(
        trace, load_agent(cfg, agent), mode=mode, changes=changes, overrides=answers, permissions=permissions, seed=seed,
        match=MatchPolicy(match, order, tuple(ignore or ())), store=store, save=True,  # type: ignore[arg-type]
    )  # fmt: skip
    report = None
    if result.bundle is not None and result.run.status in ("completed", "agent_error"):
        report = run_compare(trace, result.bundle, store=store, save=True)
    if as_json:
        emit(
            {
                "run": result.run.model_dump(mode="json"),
                "report": report.model_dump(mode="json") if report else None,
            }
        )
    else:
        console.print(render.replay_run(result.run))
        if report:
            console.print()
            console.print(render.comparison(report))
    if result.run.status in ("invalid", "limit_exceeded"):
        raise typer.Exit(3)


# -- analysis ---------------------------------------------------------------------------------


@app.command()
def compare(
    baseline: Annotated[str, typer.Argument(help="Execution that behaved well.")],
    candidate: Annotated[str, typer.Argument(help="Execution to check.")],
    rules: Annotated[Path | None, typer.Option(help="YAML file with rules to check on both sides.")] = None,
    rule: Annotated[
        list[str] | None, typer.Option(help="One rule in YAML, e.g. 'before: [verify, pay]'.")
    ] = None,
    test_cause: Annotated[
        str | None,
        typer.Option(
            "--test-cause", metavar="AGENT", help="Re-run this registered agent to test the suspected cause."
        ),
    ] = None,
    fail_on: Annotated[str, typer.Option(help="Exit 1 on: never, meaningful or uncertain.")] = "never",
    all_rows: Annotated[bool, typer.Option("--all", help="Show identical steps too.")] = False,
    as_json: Json = False,
) -> None:
    """Find the first meaningful divergence between two executions."""
    from ..divergence import compare as run_compare

    if fail_on not in ("never", "meaningful", "uncertain"):
        raise ConfigError("--fail-on is never, meaningful or uncertain.")
    store = state.store
    a, b = store.load(baseline), store.load(candidate)
    report = run_compare(a, b, rules=rules_from(rules, rule), store=store)
    if test_cause:
        from ..replay import test_cause as run_test

        report = run_test(report, a, b, load_agent(state.cfg, test_cause))
    report.id = store.save_document(
        "regression_reports",
        report,
        baseline_id=report.baseline_id,
        candidate_id=report.candidate_id,
        kind="comparison",
        verdict=report.verdict,
    )
    if as_json:
        emit(report)
    else:
        console.print(render.comparison(report, all_rows=all_rows))
    if (fail_on != "never" and report.verdict == "diverged") or (
        fail_on == "uncertain" and report.verdict == "inconclusive"
    ):
        raise typer.Exit(1)


@app.command()
def diagnose(
    trace: Ref,
    rules: Annotated[Path | None, typer.Option(help="YAML file with rules.")] = None,
    as_json: Json = False,
) -> None:
    """Look for known failure patterns in one execution."""
    from ..diagnostics import diagnose as run_diagnose
    from ..evaluation import load_rules

    store = state.store
    b = store.load(trace)
    d = run_diagnose(b, load_rules(rules_from(rules), allow_python=True) or None)
    store.save_document("diagnoses", d, trace_id=b.trace.trace_id)
    if as_json:
        emit(d)
        return
    console.print(Text(safe(d.summary, 600), style="bold"))
    console.print()
    console.print(render.findings(d.findings))
    if d.evaluation:
        console.print(render.evaluation(d.evaluation))


@app.command()
def evaluate(
    trace: Annotated[
        str | None, typer.Argument(help="Trace id, unique id prefix, label or name.", show_default=False)
    ] = None,
    rules: Annotated[Path | None, typer.Option(help="YAML file with rules.")] = None,
    rule: Annotated[
        list[str] | None, typer.Option(help="One rule in YAML, e.g. 'max_tool_calls: 8'.")
    ] = None,
    list_rules: Annotated[bool, typer.Option("--list", help="List the available rules.")] = False,
    as_json: Json = False,
) -> None:
    """Check rules against one execution. Exit 1 if one fails, 3 if one cannot be decided."""
    from ..evaluation import evaluate as run_evaluate
    from ..evaluation import load_rules, rule_catalog

    if list_rules:
        catalog = rule_catalog()
        if as_json:
            emit(catalog)
        else:
            for r in catalog:
                console.print(Text.assemble((r["signature"], "bold"), f"\n  {r['doc'].splitlines()[0]}"))
        return
    if trace is None:
        raise ConfigError("Name the trace to check.", hint="List traces with: faultline traces")
    parsed = load_rules(rules_from(rules, rule), allow_python=True)
    if not parsed:
        raise ConfigError("Give at least one rule with --rules or --rule.")
    result = run_evaluate(bundle=state.store.load(trace), rules=parsed)
    state.store.save_evaluation(result)
    emit(result) if as_json else console.print(render.evaluation(result))
    if not result.passed:
        raise typer.Exit(1 if any(r.status in ("fail", "error") for r in result.failures) else 3)


@app.command()
def test(
    names: Annotated[list[str] | None, typer.Argument(help="Run only these tests.")] = None,
    config: Annotated[Path | None, typer.Option(help="Configuration file.")] = None,
    junit: Annotated[Path | None, typer.Option(help="Write JUnit XML here.")] = None,
    markdown: Annotated[Path | None, typer.Option(help="Write a Markdown report here.")] = None,
    no_save: Annotated[bool, typer.Option("--no-save", help="Do not store results.")] = False,
    as_json: Json = False,
) -> None:
    """Run regression tests from faultline.yaml and faultline_tests/."""
    from ..regression import exit_code, run_case
    from ..reporting.text import junit_xml, tests_markdown

    if config is not None:
        state.config_path = config
    cfg = state.cfg
    cases = [c for c in cfg.tests if not names or c.name in names]
    unknown = set(names or []) - {c.name for c in cfg.tests}
    if unknown:
        raise ConfigError(
            f"No test named {', '.join(sorted(unknown))}. Known tests: {', '.join(c.name for c in cfg.tests) or 'none'}."
        )
    if not cases:
        raise ConfigError(
            "There are no regression tests.",
            hint="Create one with: faultline promote NAME --baseline TRACE --agent AGENT",
        )
    store = None if no_save else state.store
    reports = [run_case(c, cfg, store=store) for c in cases]
    if junit:
        junit.write_text(junit_xml(reports), encoding="utf-8")
    md = tests_markdown(reports)
    if markdown:
        markdown.write_text(md, encoding="utf-8")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as f:
            f.write(md)
    emit([r.model_dump(mode="json") for r in reports]) if as_json else console.print(render.tests(reports))
    raise typer.Exit(exit_code(reports))


@app.command()
def promote(
    name: Annotated[str, typer.Argument(help="Name of the new test.")],
    baseline: Annotated[str, typer.Option(help="Execution that behaved well.")],
    agent: Annotated[str, typer.Option(help="Registered agent.")],
    candidate: Annotated[
        str | None, typer.Option(help="Failing execution whose configuration to test.")
    ] = None,
    change: Annotated[
        list[str] | None, typer.Option("--set", help="Configuration to test instead: name=value.")
    ] = None,
    mode: Annotated[str, typer.Option(help="run, fixture or counterfactual.")] = "run",
    rules: Annotated[Path | None, typer.Option(help="YAML file with rules.")] = None,
    rule: Annotated[list[str] | None, typer.Option(help="One rule in YAML.")] = None,
    directory: Annotated[
        Path | None, typer.Option(help="Default: faultline_tests next to faultline.yaml.")
    ] = None,
    force: Annotated[bool, typer.Option("--force", help="Replace an existing test.")] = False,
) -> None:
    """Turn a failure you observed into a regression test."""
    from ..regression import promote as run_promote

    if mode not in ("run", "fixture", "counterfactual"):
        raise ConfigError("--mode is run, fixture or counterfactual.")
    cfg = state.cfg
    load_agent(cfg, agent)
    spec, fixture = run_promote(
        state.store, name, baseline, agent, directory or cfg.root / "faultline_tests", candidate=candidate, mode=mode,
        rules=rules_from(rules, rule), config=settings(cfg, agent, change) if change else None, force=force,
    )  # fmt: skip
    console.print(
        f"Wrote {spec}\nWrote {fixture}\nReview the fixture before committing it: it contains recorded inputs and outputs.\nRun it with: faultline test {name}",
        markup=False,
    )


@app.command()
def benchmark(
    dataset: Annotated[
        str, typer.Option(help="local-demo, a stored dataset, or a JSONL file.")
    ] = "local-demo",
    agent: Annotated[str, typer.Option(help="Registered agent.")] = "demo-refund",
    variant: Annotated[
        list[str] | None, typer.Option(help="name:key=value[,key=value]. The first is the baseline.")
    ] = None,
    trials: Annotated[int, typer.Option(min=1, max=1000)] = 1,
    seed: Annotated[int, typer.Option(help="Seed for resampling and trial order.")] = 0,
    fail_on_regression: Annotated[
        bool, typer.Option("--fail-on-regression", help="Exit 1 if a task that passed now fails.")
    ] = False,
    as_json: Json = False,
) -> None:
    """Run every task in a dataset with several configurations and compare them."""
    from ..datasets import load_dataset, save_to_store
    from ..experiments import run_experiment
    from .experiments import DEMO_VARIANTS, demo_dataset, experiment_table, parse_variants

    cfg, store = state.cfg, state.store
    if dataset == "local-demo":
        data = demo_dataset()
        _demo_pricing()
    else:
        data = load_dataset(dataset, store)
    chosen = parse_variants(variant or (DEMO_VARIANTS if agent == "demo-refund" else []))
    if not chosen:
        raise ConfigError("Give at least one --variant, for example --variant v1:prompt=v1")
    save_to_store(data, store)
    with console.status("Running...") if not as_json else _nothing():
        report = run_experiment(
            f"{data.name}: {' vs '.join(v.name for v in chosen)}",
            load_agent(cfg, agent),
            data,
            chosen,
            trials=trials,
            seed=seed,
            store=store,
        )
    emit(report) if as_json else console.print(experiment_table(report))
    if fail_on_regression and any(c.regressions for c in report.comparisons):
        raise typer.Exit(1)


def _demo_pricing() -> None:
    from ..demo import PRICING

    runtime.configure(pricing={**PRICING, **{k: v.model_dump() for k, v in runtime.pricing.items()}})


def _nothing() -> Any:
    import contextlib

    return contextlib.nullcontext()


@app.command()
def simulate(
    fault: Annotated[
        list[str] | None,
        typer.Option(help="kind:tool[:call], e.g. timeout:get_order or timeout:get_order:2."),
    ] = None,
    agent: Annotated[str, typer.Option(help="Registered agent.")] = "demo-refund",
    input: Annotated[str | None, typer.Option(help="Task input as JSON (default: the demo task).")] = None,
    change: Annotated[list[str] | None, typer.Option("--set", help="Configuration: name=value.")] = None,
    seed: Annotated[int, typer.Option()] = 0,
    list_faults: Annotated[bool, typer.Option("--list", help="List the kinds of fault.")] = False,
    as_json: Json = False,
) -> None:
    """Run an agent while its tools misbehave, and see how it copes."""
    from .experiments import fault_kinds, simulate_faults

    if list_faults:
        emit(fault_kinds()) if as_json else console.print("\n".join(fault_kinds()))
        return
    if not fault:
        raise ConfigError("Give at least one --fault, for example --fault timeout:get_order (see --list).")
    try:
        task = json.loads(input) if input is not None else None
    except ValueError as e:
        raise ConfigError(f"--input is not valid JSON: {e}") from e
    if task is None:
        from ..demo import TASK

        task = TASK
    clean, faulty, report, findings = simulate_faults(
        load_agent(state.cfg, agent), task, settings(state.cfg, agent, change), fault, seed, state.store
    )
    if as_json:
        emit(
            {
                "clean": clean,
                "faulty": faulty,
                "comparison": report.model_dump(mode="json"),
                "findings": [f.model_dump(mode="json") for f in findings],
            }
        )
        return
    console.print(render.comparison(report))
    console.print()
    console.print(render.findings(findings))


# -- moving data ---------------------------------------------------------------------------------


@app.command("export")
def export_(
    traces: Annotated[list[str], typer.Argument(help="Traces to export.")],
    output: Annotated[
        Path | None, typer.Option("-o", "--output", help="File to write (default: standard output).")
    ] = None,
    format: Annotated[str, typer.Option(help="jsonl or otlp.")] = "jsonl",
    no_content: Annotated[
        bool, typer.Option("--no-content", help="Leave out inputs, outputs and artifacts.")
    ] = False,
    raw: Annotated[bool, typer.Option("--raw", help="Do not redact again on export.")] = False,
) -> None:
    """Write traces to a portable file."""
    import io

    from ..storage.transfer import export_traces

    store = state.store
    buffer = io.StringIO()
    if format == "otlp":
        from ..integrations.otel import to_otlp

        merged: dict[str, Any] = {"resourceSpans": []}
        for ref in traces:
            b = store.load(ref)
            if no_content:
                raise ConfigError("--no-content is only available for jsonl.")
            merged["resourceSpans"] += to_otlp(b)["resourceSpans"]
        buffer.write(json.dumps(merged if raw else runtime.policy.clean(merged)) + "\n")
    elif format == "jsonl":
        export_traces(store, traces, buffer, sanitize=None if raw else runtime.policy, content=not no_content)
    else:
        raise ConfigError("--format is jsonl or otlp.")
    if output:
        output.write_text(buffer.getvalue(), encoding="utf-8")
        err_console.print(f"Wrote {len(traces)} trace(s) to {output}")
    else:
        sys.stdout.write(buffer.getvalue())


@app.command("import")
def import_(
    file: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    format: Annotated[str, typer.Option(help="auto, jsonl or otlp.")] = "auto",
    label: Annotated[str | None, typer.Option(help="Label for the imported trace.")] = None,
    partial: Annotated[bool, typer.Option("--partial", help="Accept a file that was cut short.")] = False,
    as_json: Json = False,
) -> None:
    """Read traces from a file. Content is treated as data and never executed."""
    from ..core.errors import ImportFormatError
    from ..storage.transfer import import_traces, store_events

    store = state.store
    if format == "auto":
        with file.open(encoding="utf-8", errors="replace") as f:
            format = "otlp" if '"resourceSpans"' in f.read(4096) else "jsonl"
    if format == "otlp":
        from ..integrations.otel import from_otlp

        if file.stat().st_size > 512 * 1024 * 1024:
            raise ImportFormatError("OTLP files over 512 MB are not supported.")
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (ValueError, RecursionError) as e:
            raise ImportFormatError(f"{file} is not valid JSON: {e}") from e
        ids = []
        for events in from_otlp(data):
            for event in events:
                event.data = runtime.policy.clean(event.data)
            ids.append(store_events(store, events, label))
    elif format == "jsonl":
        ids = import_traces(store, file, allow_partial=partial, label=label)
    else:
        raise ConfigError("--format is auto, jsonl or otlp.")
    emit({"imported": ids}) if as_json else console.print("\n".join(f"Imported {i}" for i in ids))


@app.command()
def report(
    baseline: Annotated[str, typer.Argument(help="Baseline trace, or the id of a saved report.")],
    candidate: Annotated[str | None, typer.Argument()] = None,
    output: Annotated[Path | None, typer.Option("-o", "--output")] = None,
) -> None:
    """Write a comparison as Markdown, for a pull request or an issue."""
    from ..core.reports import DivergenceReport
    from ..divergence import compare as run_compare
    from ..reporting.text import comparison_markdown

    if output and output.suffix.lower() in (".html", ".htm", ".pdf", ".json"):
        raise ConfigError(
            f"Reports are Markdown, so {output.name} would be misleading.",
            hint="Use a .md file, or `faultline compare --json` for JSON.",
        )
    store = state.store
    if candidate is None:
        r = DivergenceReport.model_validate(store.get_document("regression_reports", baseline)["data"])
    else:
        r = run_compare(baseline, candidate, store=store)
    text = comparison_markdown(r)
    if output:
        output.write_text(text, encoding="utf-8")
        err_console.print(f"Wrote {output}")
    else:
        print(text)


@app.command()
def clean(
    older_than_days: Annotated[float | None, typer.Option(min=0)] = None,
    keep_last: Annotated[int | None, typer.Option(min=0)] = None,
    everything: Annotated[
        bool, typer.Option("--all", help="Delete every trace in this project, labelled ones included.")
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", help="Delete. Without this, only report what would go.")
    ] = False,
) -> None:
    """Delete old traces (defaults to the `retention` settings). Labelled traces are kept."""
    r = state.cfg.retention
    days = older_than_days if older_than_days is not None else None if everything else r.older_than_days
    keep = (
        0
        if everything
        else keep_last
        if keep_last is not None
        else r.keep_last
        if older_than_days is None
        else None
    )
    if days is None and keep is None:
        raise ConfigError(
            "Nothing to do.",
            hint="Use --older-than-days, --keep-last or --all, or set `retention` in faultline.yaml.",
        )
    n = state.store.prune(older_than_days=days, keep_last=keep, dry_run=not yes, labelled=everything)
    console.print(
        f"Deleted {n} trace(s)." if yes else f"Would delete {n} trace(s). Add --yes to delete them."
    )


def _version(value: bool) -> None:
    if value:
        print(f"faultline {__version__}")
        raise typer.Exit


@app.command(hidden=True)
def version() -> None:
    """Print the version."""
    _version(True)


def main() -> None:
    """Entry point: turns expected errors into a message and an exit code."""
    if sys.argv[1:] in (["--version"], ["-V"]):
        print(f"faultline {__version__}")
        return
    try:
        app()
    except FaultlineError as e:
        err_console.print(Text.assemble(("Error: ", "bold red"), safe(e.message, 2000)))
        if e.hint:
            err_console.print(safe(e.hint, 500), style=DIM)
        sys.exit(2)
    except BrokenPipeError:
        # The reader (head, less) went away.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)
    except (OSError, SQLAlchemyError) as e:
        text = (
            f"{e.strerror}: {e.filename}" if isinstance(e, OSError) and e.filename else str(e).splitlines()[0]
        )
        err_console.print(Text.assemble(("Error: ", "bold red"), safe(text, 2000)))
        sys.exit(2)
    finally:
        runtime.close()


__all__ = ["app", "default_home", "main"]
