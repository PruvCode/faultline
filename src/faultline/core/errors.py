"""Exception hierarchy. Every error a user can hit has a stable ``code``."""

from __future__ import annotations

from typing import Any


class FaultlineError(Exception):
    code = "faultline_error"

    def __init__(self, message: str, *, hint: str | None = None, **details: Any) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.details = details


class ConfigError(FaultlineError):
    code = "config_error"


class NotFoundError(FaultlineError):
    code = "not_found"


class AmbiguousReferenceError(FaultlineError):
    code = "ambiguous_reference"


class RecordingError(FaultlineError):
    """Raised only in strict recording mode; otherwise counted and reported."""

    code = "recording_error"


class StorageError(FaultlineError):
    code = "storage_error"


class SchemaVersionError(FaultlineError):
    code = "schema_version"


class ImportFormatError(FaultlineError):
    code = "import_format"


class PermissionDeniedError(FaultlineError):
    code = "permission_denied"


class LimitExceededError(FaultlineError):
    code = "limit_exceeded"


class ReplayError(FaultlineError):
    code = "replay_error"


class UnmatchedCallError(ReplayError):
    """A re-executed call has no compatible recorded response."""

    code = "unmatched_call"


class FixtureFidelityError(ReplayError):
    """A recorded response exists but cannot be faithfully rebuilt."""

    code = "fixture_fidelity"


class SideEffectBlockedError(ReplayError):
    code = "side_effect_blocked"


class RecordedCallError(Exception):
    """Stands in for a recorded exception whose original type is not importable.

    FAULTLINE never imports exception classes named by trace data; only builtin
    exceptions and classes registered through ``register_exception`` are rebuilt.
    """

    def __init__(self, type_name: str, message: str) -> None:
        super().__init__(f"{type_name}: {message}")
        self.type_name = type_name
        self.recorded_message = message
