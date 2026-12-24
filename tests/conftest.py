"""Every test gets its own data directory and a clean runtime."""

from __future__ import annotations

import pytest

from faultline.sdk.runtime import runtime
from faultline.storage.store import Store


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    for name in (
        "FAULTLINE_HOME",
        "FAULTLINE_PROJECT",
        "FAULTLINE_DATABASE_URL",
        "FAULTLINE_STRICT",
        "FAULTLINE_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    runtime.reset()
    runtime.configure(home=tmp_path / "home", strict=True)
    yield
    runtime.strict = False
    runtime.reset()


@pytest.fixture
def store() -> Store:
    return runtime.store
