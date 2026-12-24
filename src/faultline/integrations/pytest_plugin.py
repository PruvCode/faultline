"""pytest plugin.

* ``pytest --faultline faultline_tests`` runs FAULTLINE regression tests as pytest items.
* The ``faultline`` fixture records an agent and compares it with a stored baseline.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.getgroup("faultline").addoption(
        "--faultline", action="store_true", help="Collect FAULTLINE regression tests (YAML files)."
    )


def pytest_collect_file(file_path: Path, parent: pytest.Collector) -> pytest.Collector | None:
    if not parent.config.getoption("--faultline") or file_path.suffix not in (".yaml", ".yml"):
        return None
    from ..core.config import load_config

    cfg = load_config()
    if not any(file_path.resolve() in {p.resolve() for p in cfg.root.glob(g)} for g in cfg.test_files):
        return None
    return _File.from_parent(parent, path=file_path)


class _File(pytest.File):
    def collect(self) -> Iterator[pytest.Item]:
        from ..core.config import load_case

        case = load_case(self.path)
        yield _Item.from_parent(self, name=case.name, case=case)


class _Item(pytest.Item):
    def __init__(self, *, case: Any, **kw: Any) -> None:
        super().__init__(**kw)
        self.case = case

    def runtest(self) -> None:
        from ..core.config import load_config
        from ..regression.runner import run_case

        report = run_case(self.case, load_config())
        if not report.passed:
            raise RegressionError(report)

    def repr_failure(self, excinfo: pytest.ExceptionInfo[BaseException], style: Any = None) -> Any:
        return (
            str(excinfo.value)
            if isinstance(excinfo.value, RegressionError)
            else super().repr_failure(excinfo)
        )

    def reportinfo(self) -> tuple[Path, int, str]:
        return self.path, 0, f"faultline: {self.name}"


class RegressionError(AssertionError):
    def __init__(self, report: Any) -> None:
        lines = [f"{report.name}: {report.status}. {report.message}"]
        if report.divergence and (first := report.divergence.get(report.divergence.first_meaningful)):
            lines += [f"First meaningful divergence: {first.title}", f"  {first.explanation}"]
        super().__init__("\n".join(lines))


class Recorder:
    """What the ``faultline`` fixture returns."""

    def run(self, agent: Any, input: Any = None, config: dict[str, Any] | None = None) -> Any:
        """Run and record. An exception from the agent is raised here."""
        from ..sdk.runner import run_agent

        r = run_agent(agent, input, config)
        if r.error:
            raise r.error
        return r

    def check(self, run: Any, baseline: str | Path | None = None, rules: Any = ()) -> None:
        """Fail unless the rules hold and the run does not meaningfully differ from
        the baseline, an exported trace."""
        from ..divergence import compare
        from ..evaluation import evaluate, load_rules
        from ..storage.transfer import load_file

        loaded = load_rules(list(rules), allow_python=True)
        if loaded:
            result = evaluate(bundle=run.bundle, rules=loaded)
            assert result.passed, "; ".join(f"{b.rule}: {b.message}" for b in result.failures)
        if baseline is not None:
            d = compare(load_file(baseline), run.bundle, rules=loaded)
            assert d.verdict in ("identical", "equivalent"), d.summary


@pytest.fixture
def faultline() -> Recorder:
    return Recorder()
