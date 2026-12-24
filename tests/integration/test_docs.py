"""Documentation that can go wrong without anyone noticing."""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PAGES = [p for p in [*ROOT.glob("*.md"), *(ROOT / "docs").glob("*.md"), *(ROOT / "benchmarks").glob("*.md")]]


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
def test_links_and_code(page):
    text = page.read_text()
    for target in re.findall(r"\]\(([^)#\s]+)[^)]*\)", text):
        if "://" not in target:
            assert (page.parent / target).exists(), target
    for block in re.findall(r"```python\n(.*?)```", text, re.S):
        ast.parse(block)


def test_generated_pages_are_current():
    p = subprocess.run(
        [sys.executable, "scripts/gen_docs.py", "--check"], cwd=ROOT, capture_output=True, text=True
    )
    assert p.returncode == 0, p.stdout


def test_configuration_example_is_valid(tmp_path):
    from faultline.core.config import load_config

    block = re.search(r"```yaml\n(version.*?)```", (ROOT / "docs/configuration.md").read_text(), re.S)
    (tmp_path / "faultline.yaml").write_text(block[1])
    assert load_config(tmp_path / "faultline.yaml").capture.is_sensitive("iban")


def test_examples(tmp_path):
    p = subprocess.run(
        [sys.executable, ROOT / "examples/quickstart.py"], cwd=tmp_path, capture_output=True, text=True
    )
    assert "check_policy was not called" in p.stdout, p.stderr
    p = subprocess.run(
        [sys.executable, ROOT / "examples/robustness.py"], cwd=tmp_path, capture_output=True, text=True
    )
    assert "success: True, faults injected: 1" in p.stdout, p.stderr
    for prompt, code in (("v1", 0), ("v2", 1)):
        d = tmp_path / prompt
        (d / "faultline_tests").mkdir(parents=True)
        for f in ("agent.py", "faultline.yaml", "faultline_tests/policy.yaml"):
            (d / f).write_text(
                (ROOT / "examples/support_agent" / f)
                .read_text()
                .replace("config: {prompt: v1}", f"config: {{prompt: {prompt}}}")
            )
        assert (
            subprocess.run([sys.executable, "-m", "faultline", "test"], cwd=d, capture_output=True).returncode
            == code
        )
