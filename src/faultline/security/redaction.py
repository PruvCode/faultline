"""Capture policy: what is recorded, and what is masked before it reaches disk.

Pattern matching reduces accidental exposure; it cannot recognise every secret.
See docs/threat-model.md.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

REDACTED = "[REDACTED]"
REASONING_OMITTED = "[OMITTED: model reasoning]"
NOT_CAPTURED = {"$repr": "<not captured by policy>"}

SENSITIVE_FIELDS: tuple[str, ...] = (
    "password", "passwd", "passphrase", "secret", "client_secret", "api_key", "apikey", "access_key",
    "secret_key", "private_key", "authorization", "proxy_authorization", "cookie", "set_cookie",
    "access_token", "refresh_token", "id_token", "auth_token", "bearer_token", "session_token", "token",
    "credential", "credentials", "ssn", "credit_card", "card_number", "cvv", "x_api_key",
)  # fmt: skip
REASONING_FIELDS = frozenset(
    {
        "reasoning_content",
        "reasoning_text",
        "thinking",
        "encrypted_content",
        "chain_of_thought",
        "redacted_thinking",
    }
)
REASONING_BLOCKS = frozenset({"thinking", "redacted_thinking", "reasoning"})

_SECRET_VALUES = re.compile(
    r"""(?x)
    \bsk-[A-Za-z0-9_-]{16,}
  | \b(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{16,}
  | \bgh[pousr]_[A-Za-z0-9]{30,} | \bgithub_pat_[A-Za-z0-9_]{40,}
  | \bAKIA[0-9A-Z]{16}\b | \bAIza[0-9A-Za-z_-]{35}
  | \bxox[abprs]-[A-Za-z0-9-]{10,} | \bhf_[A-Za-z0-9]{30,}
  | \beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}
  | (?i:\bbearer\s+)[A-Za-z0-9._~+/=-]{12,}
  | -----BEGIN\ [A-Z\ ]*PRIVATE\ KEY-----[\s\S]*?-----END\ [A-Z\ ]*PRIVATE\ KEY-----
  | (?<=://)[^/\s:@]+:[^/\s@]+(?=@)
    """
)
# Cheap test that rules out almost every string before the full pattern runs.
_HINT = re.compile(r"sk-|[spr]k_|gh[pousr]_|github_pat|AKIA|AIza|xox|hf_|eyJ|earer|EARER|PRIVATE KEY|://")


class CapturePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    capture_inputs: bool = True
    capture_outputs: bool = True
    capture_exceptions: bool = True
    redact: bool = True
    sensitive_fields: tuple[str, ...] = SENSITIVE_FIELDS
    extra_sensitive_fields: tuple[str, ...] = ()
    extra_patterns: tuple[str, ...] = ()
    skip_names: tuple[str, ...] = ()
    """Tool/model names whose content is never captured."""
    inline_limit_bytes: int = Field(default=8192, ge=256)
    max_value_bytes: int = Field(default=16 * 1024 * 1024, ge=1024)

    _fields: frozenset[str] = PrivateAttr(default=frozenset())
    _extra: tuple[re.Pattern[str], ...] = PrivateAttr(default=())

    def model_post_init(self, _: Any) -> None:
        self._fields = frozenset(_norm_key(f) for f in (*self.sensitive_fields, *self.extra_sensitive_fields))
        self._extra = tuple(re.compile(p) for p in self.extra_patterns)

    def is_sensitive(self, key: str) -> bool:
        k = _norm_key(key)
        return k in self._fields or k.endswith(
            ("_password", "_secret", "_api_key", "_access_token", "_private_key")
        )

    def text(self, s: str) -> str:
        if not self.redact:
            return s
        if _HINT.search(s):
            s = _SECRET_VALUES.sub(REDACTED, s)
        for p in self._extra:
            s = p.sub(REDACTED, s)
        return s

    def clean(self, v: Any) -> Any:
        """Redacted copy of JSON data. Model reasoning is removed even when
        ``redact`` is off."""
        t = type(v)
        if t is str:
            return self.text(v)
        if t is list:
            return [self.clean(x) for x in v]
        if t is dict:
            if v.get("type") in REASONING_BLOCKS and len(v) > 1:
                return {"type": v["type"], "omitted": REASONING_OMITTED}
            out: dict[str, Any] = {}
            for k, x in v.items():
                if k in REASONING_FIELDS and x:
                    out[k] = REASONING_OMITTED
                elif (
                    self.redact
                    and x is not None
                    and self.is_sensitive(k)
                    and not isinstance(x, bool | int | float)
                ):
                    out[k] = REDACTED
                else:
                    out[self.text(k)] = self.clean(x)
            return out
        return v


def _norm_key(k: str) -> str:
    # apiKey, API-Key and api_key are the same field.
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", k).replace("-", "_").replace(" ", "_").lower()


def contains_redaction(v: Any) -> bool:
    if isinstance(v, str):
        return REDACTED in v
    items: Iterable[Any] = v if isinstance(v, list) else v.values() if isinstance(v, dict) else ()
    return any(contains_redaction(x) for x in items)
