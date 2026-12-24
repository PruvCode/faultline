"""Process-wide configuration. Nothing is opened until the first trace."""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..recorder.recorder import Recorder
from ..security.redaction import CapturePolicy
from .usage import Price

if TYPE_CHECKING:
    from ..storage.store import Store

DEFAULT_PROJECT = "default"

log = logging.getLogger("faultline")


def _flag(name: str, default: bool = False) -> bool:
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() not in ("", "0", "false", "no", "off")


class Runtime:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._recorder: Recorder | None = None
        self._warned: set[str] = set()
        self.reset()

    def reset(self) -> None:
        self.close()
        self.enabled = _flag("FAULTLINE_ENABLED", True)
        self.strict = _flag("FAULTLINE_STRICT")
        self.auto_trace = _flag("FAULTLINE_AUTO_TRACE")
        self.project = os.environ.get("FAULTLINE_PROJECT", DEFAULT_PROJECT)
        self.home: Path | None = None
        self.policy = CapturePolicy()
        self.pricing: dict[str, Price] = {}
        self.recorder_options: dict[str, Any] = {}

    def configure(
        self, *, home: Path | str | None = None, project: str | None = None, enabled: bool | None = None,
        strict: bool | None = None, auto_trace: bool | None = None, policy: CapturePolicy | None = None,
        pricing: Mapping[str, Price | Mapping[str, float]] | None = None, **recorder_options: Any,
    ) -> None:  # fmt: skip
        """Change settings. Open recorders are flushed and closed first."""
        with self._lock:
            self.close()
            if home is not None:
                self.home = Path(home)
            if project is not None:
                self.project = project
            if enabled is not None:
                self.enabled = enabled
            if strict is not None:
                self.strict = strict
            if auto_trace is not None:
                self.auto_trace = auto_trace
            if policy is not None:
                self.policy = policy
            if pricing is not None:
                self.pricing = {k: Price.model_validate(v) for k, v in pricing.items()}
            self.recorder_options.update(recorder_options)

    @property
    def recorder(self) -> Recorder:
        if self._recorder is None:
            with self._lock:
                if self._recorder is None:
                    # SQLAlchemy is slow to import, so only pay for it when recording.
                    from ..storage.store import Store

                    store = Store(
                        self.home, project=self.project, inline_limit=self.policy.inline_limit_bytes
                    )
                    self._recorder = Recorder(store, self.policy, strict=self.strict, **self.recorder_options)
        return self._recorder

    @property
    def store(self) -> Store:
        return self.recorder.store

    def flush(self, timeout: float = 10.0) -> bool:
        return self._recorder.flush(timeout) if self._recorder else True

    def close(self) -> None:
        with self._lock:
            if self._recorder is not None:
                self._recorder.close()
                self._recorder.store.close()
                self._recorder = None

    def warn_once(self, message: str) -> None:
        if message not in self._warned:
            self._warned.add(message)
            log.warning("faultline: %s", message)


runtime = Runtime()
configure = runtime.configure
flush = runtime.flush
