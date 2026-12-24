"""faultline.yaml: project settings, agents that may be re-run, regression tests."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..security.redaction import CapturePolicy
from ..storage.store import DEFAULT_PROJECT
from .errors import ConfigError

FILENAMES = ("faultline.yaml", "faultline.yml")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Variable(_Strict):
    """Something a counterfactual replay may change."""

    type: Literal["string", "number", "integer", "boolean", "json"] = "string"
    default: Any = None
    choices: list[Any] | None = None


class LiveSettings(_Strict):
    """Permissions for live mode. They apply only when --live is also given."""

    models: bool = False
    tools: list[str] = []
    side_effects: list[str] = []
    hosts: list[str] = []
    max_calls: int = Field(default=50, ge=1)
    max_cost_usd: float | None = Field(default=None, ge=0)
    max_seconds: float = Field(default=300, gt=0)


class AgentConfig(_Strict):
    target: str
    description: str = ""
    variables: dict[str, Variable] = {}
    live: LiveSettings | None = None


class MatchSettings(_Strict):
    mode: Literal["strict", "canonical"] = "canonical"
    order: Literal["any", "sequential"] = "any"
    volatile: list[str] = []


class RegressionCase(_Strict):
    name: str
    agent: str
    mode: Literal["run", "fixture", "counterfactual"] = "run"
    """``run``: execute the agent as is; every call must be free and local.
    ``fixture``: recorded answers only. ``counterfactual``: change ``config``
    relative to the baseline."""
    baseline: str | None = None
    """Path of an exported trace, relative to the file that defines the test."""
    input: Any = None
    config: dict[str, Any] = {}
    rules: list[Any] = []
    allow_divergence: Literal["none", "uncertain", "any"] = "uncertain"
    """Largest difference from the baseline that still passes."""
    match: MatchSettings = MatchSettings()
    allow_hosts: tuple[str, ...] = ()
    """``run`` mode only: hosts the agent may contact, e.g. ``127.0.0.1``. Everything else is blocked."""


class Retention(_Strict):
    older_than_days: float | None = None
    keep_last: int | None = None


class FaultlineConfig(_Strict):
    version: Literal[1] = 1
    project: str = DEFAULT_PROJECT
    home: str | None = None
    offline: bool = True
    """Refuse live replay. Recording and analysis never use the network."""
    capture: CapturePolicy = CapturePolicy()
    pricing: dict[str, dict[str, float]] = {}
    retention: Retention = Retention()
    agents: dict[str, AgentConfig] = {}
    tests: list[RegressionCase] = []
    test_files: list[str] = ["faultline_tests/*.yaml"]

    _root: Path = Path(".")

    @property
    def root(self) -> Path:
        return self._root


def find_config(start: Path | None = None) -> Path | None:
    here = (start or Path.cwd()).resolve()
    for d in (here, *here.parents):
        for n in FILENAMES:
            if (d / n).is_file():
                return d / n
    return None


def load_settings() -> FaultlineConfig | None:
    """The nearest configuration file without its regression tests, for the SDK."""
    p = find_config()
    if p is None or not _valid(FaultlineConfig, p):
        return None
    cfg = FaultlineConfig.model_validate(_read(p))
    cfg._root = p.resolve().parent
    return cfg


def load_config(path: Path | str | None = None) -> FaultlineConfig:
    """Read a configuration file. Without one, defaults apply."""
    p = Path(path) if path else find_config()
    if p is None:
        cfg = FaultlineConfig()
        cfg._root = Path.cwd()
        return cfg
    cfg = FaultlineConfig.model_validate(_read(p)) if _valid(FaultlineConfig, p) else FaultlineConfig()
    cfg._root = p.resolve().parent
    names: set[str] = set()
    for case in cfg.tests:
        case.baseline = _absolute(cfg.root, case.baseline)
    for pattern in cfg.test_files:
        for f in sorted(cfg.root.glob(pattern)):
            cfg.tests.append(load_case(f))
    for case in cfg.tests:
        if case.name in names:
            raise ConfigError(f"Two regression tests are named {case.name!r}.")
        names.add(case.name)
        if case.mode != "run" and not case.baseline:
            raise ConfigError(f"Test {case.name!r}: mode {case.mode!r} needs a baseline.")
    return cfg


def load_case(path: Path) -> RegressionCase:
    _valid(RegressionCase, path)
    case = RegressionCase.model_validate(_read(path))
    case.baseline = _absolute(path.parent, case.baseline)
    return case


def _absolute(root: Path, p: str | None) -> str | None:
    return str((root / p).resolve()) if p else None


def _read(p: Path) -> Any:
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        raise ConfigError(f"{p} does not exist.") from None
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        raise ConfigError(f"{p} is not valid YAML: {e}") from e


def _valid(model: type[BaseModel], p: Path) -> bool:
    try:
        model.model_validate(_read(p))
    except ValidationError as e:
        lines = [f"  {'.'.join(map(str, x['loc'])) or '(top level)'}: {x['msg']}" for x in e.errors()[:8]]
        raise ConfigError(f"{p} is not valid:\n" + "\n".join(lines)) from e
    return True


BUILTIN_AGENTS = {
    "demo-refund": AgentConfig(
        target="faultline.demo:refund_agent",
        description="Built-in refund agent with a scripted local model",
        variables={
            "prompt": Variable(default="v1", choices=["v1", "v2", "v3"]),
            "model": Variable(default="scripted-large", choices=["scripted-large", "scripted-small"]),
        },
    )  # fmt: skip
}


def agents_of(cfg: FaultlineConfig) -> dict[str, AgentConfig]:
    return {**BUILTIN_AGENTS, **cfg.agents}


def load_agent(cfg: FaultlineConfig, name: str) -> Any:
    """Import a registered agent. Only the user's own configuration names code
    to run; trace files and API requests can only pick from that list."""
    spec = agents_of(cfg).get(name)
    if spec is None:
        known = ", ".join(agents_of(cfg))
        raise ConfigError(
            f"No agent named {name!r}. Registered agents: {known}.",
            hint="Add it under `agents:` in faultline.yaml.",
        )
    module, _, attr = spec.target.partition(":")
    if not attr:
        raise ConfigError(f"Agent {name!r}: target must look like 'package.module:function'.")
    root = str(cfg.root)
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        fn: Any = importlib.import_module(module)
        for part in attr.split("."):
            fn = getattr(fn, part)
    except (ImportError, AttributeError) as e:
        raise ConfigError(f"Agent {name!r}: cannot load {spec.target!r}: {e}") from e
    if not callable(fn):
        raise ConfigError(f"Agent {name!r}: {spec.target!r} is not callable.")
    return fn
