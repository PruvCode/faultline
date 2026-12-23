"""Canonical JSON, fingerprints and volatile-field normalization."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

UUID_RE = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
# A generated token: optional short prefix, then 16+ hex characters that contain
# both a digit and a letter. Business identifiers such as ORD-1042 never match.
HEX_RE = re.compile(r"(?:[A-Za-z]{1,12}[_-])?(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{16,64}")
_ID_FULL = re.compile(rf"(?:[A-Za-z]{{1,12}}[_-])?{UUID_RE.pattern}|{HEX_RE.pattern}")

DEFAULT_VOLATILE: tuple[str, ...] = (
    "timestamp", "ts", "created_at", "updated_at", "created", "fetched_at", "generated_at", "retrieved_at", "logged_at", "received_at", "cached_at", "request_id", "requestid", "response_id",
    "trace_id", "span_id", "run_id", "event_id", "call_id", "tool_call_id", "toolu_id", "message_id",
    "idempotency_key", "nonce", "etag", "latency_ms", "duration_ms", "elapsed_ms", "elapsed",
    "x-request-id", "system_fingerprint",
)  # fmt: skip

_MISSING = object()


def dumps(value: Any) -> str:
    """Canonical JSON: sorted keys, minimal separators, 1.0 == 1."""
    return json.dumps(_numbers(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _numbers(v: Any) -> Any:
    t = type(v)
    if t is float:
        return int(v) if v.is_integer() and abs(v) < 2**53 else v
    if t is list:
        return [_numbers(x) for x in v]
    if t is dict:
        return {k: _numbers(x) for k, x in v.items()}
    return v


def sha256(data: str | bytes) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def fingerprint(value: Any) -> str:
    return sha256(dumps(value))[:32]


def is_generated_id(s: Any) -> bool:
    return isinstance(s, str) and 16 <= len(s) <= 80 and _ID_FULL.fullmatch(s) is not None


def parse_embedded_json(s: str) -> Any:
    """Decode a string that is entirely a JSON object/array, else ``_MISSING``."""
    head = s.lstrip()[:1]
    if head not in ("{", "["):
        return _MISSING
    try:
        return json.loads(s)
    except (ValueError, RecursionError):
        return _MISSING


@dataclass(frozen=True)
class Normalizer:
    """Removes run-specific noise before comparing values.

    ``volatile`` entries are field names, or dotted paths with ``*`` wildcards
    such as ``messages.*.id``. Volatile fields are dropped, not blanked, so a
    field present on one side only does not count as a difference.
    """

    volatile: tuple[str, ...] = DEFAULT_VOLATILE
    mask_generated_ids: bool = True
    parse_json_strings: bool = True

    @classmethod
    def strict(cls) -> Normalizer:
        return cls(volatile=(), mask_generated_ids=False, parse_json_strings=False)

    def extended(self, extra: Iterable[str]) -> Normalizer:
        return Normalizer(
            (*self.volatile, *(e.lower() for e in extra)), self.mask_generated_ids, self.parse_json_strings
        )

    def is_volatile(self, key: str, path: str = "") -> bool:
        return _volatile(self.volatile, key.lower(), path.lower())

    def __call__(self, value: Any, *, mask_ids: bool | None = None) -> Any:
        return self._norm(value, "", self.mask_generated_ids if mask_ids is None else mask_ids)

    def _norm(self, v: Any, path: str, mask: bool) -> Any:
        t = type(v)
        if t is str:
            if self.parse_json_strings:
                parsed = parse_embedded_json(v)
                if parsed is not _MISSING:
                    return self._norm(parsed, path, mask)
            if mask and is_generated_id(v):
                return "<generated-id>"
            return v
        if t is dict:
            out = {}
            for k, x in v.items():
                p = f"{path}.{k}" if path else k
                if not self.is_volatile(k, p):
                    out[k] = self._norm(x, p, mask)
            return out
        if t is list:
            return [self._norm(x, f"{path}.{i}" if path else str(i), mask) for i, x in enumerate(v)]
        if t is float:
            return _numbers(v)
        return v


@lru_cache(maxsize=16384)
def _volatile(patterns: tuple[str, ...], key: str, path: str) -> bool:
    for p in patterns:
        if p == key:
            return True
        if ("." in p or "*" in p) and fnmatch.fnmatchcase(path, p):
            return True
    return False
