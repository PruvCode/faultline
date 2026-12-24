"""Snapshotting of arbitrary Python values into JSON data, and back.

``snapshot`` copies a value at call time so later mutation by the application
cannot alter what was recorded. It reports how faithful the copy is:

* ``exact``  JSON-native (including tagged bytes and non-finite floats)
* ``typed``  rebuildable only with a type annotation (models, tuples, dates)
* ``lossy``  contains a ``repr`` or a truncated branch; cannot be rebuilt
"""

from __future__ import annotations

import base64
import dataclasses
import datetime as dt
import decimal
import enum
import functools
import hashlib
import math
import pathlib
import socket
import uuid
from collections.abc import Mapping
from typing import Any, Literal, get_type_hints

Fidelity = Literal["exact", "typed", "lossy"]
_RANK: dict[str, int] = {"exact": 0, "typed": 1, "lossy": 2}
_NAMES: tuple[Fidelity, ...] = ("exact", "typed", "lossy")
MAX_DEPTH = 64
RESERVED = frozenset({"$bytes", "$float", "$dict", "$repr", "$artifact", "$cycle"})
_ATOMS = (str, int, bool, type(None))


def worst(*levels: str) -> Fidelity:
    return _NAMES[max((_RANK.get(x, 2) for x in levels), default=0)]


def snapshot(value: Any) -> tuple[Any, Fidelity]:
    level = [0]
    out = _snap(value, level, 0, set())
    return out, _NAMES[level[0]]


def _raise_level(level: list[int], to: int) -> None:
    if level[0] < to:
        level[0] = to


def _snap(v: Any, level: list[int], depth: int, seen: set[int]) -> Any:
    t = type(v)
    if t in _ATOMS:
        return v
    if t is float:
        return v if math.isfinite(v) else {"$float": repr(v)}
    if depth >= MAX_DEPTH:
        _raise_level(level, 2)
        return {"$repr": "<max depth>", "type": t.__name__}
    if t is dict or t is list:
        if id(v) in seen:
            _raise_level(level, 2)
            return {"$cycle": True}
        seen.add(id(v))
        try:
            if t is list:
                return [_snap(x, level, depth + 1, seen) for x in v]
            return _snap_map(v, level, depth, seen)
        finally:
            seen.discard(id(v))
    if isinstance(v, bytes | bytearray | memoryview):
        if t is not bytes:
            _raise_level(level, 1)
        return {"$bytes": base64.b64encode(bytes(v)).decode()}
    if isinstance(v, enum.Enum):
        _raise_level(level, 1)
        return _snap(v.value, level, depth + 1, seen)
    if isinstance(v, str | int | float):  # subclasses
        _raise_level(level, 1)
        base = str if isinstance(v, str) else int if isinstance(v, int) else float
        return _snap(base(v), level, depth + 1, seen)
    if id(v) in seen:
        _raise_level(level, 2)
        return {"$cycle": True}
    seen.add(id(v))
    try:
        dump = getattr(v, "model_dump", None)
        if callable(dump) and not isinstance(v, type):
            _raise_level(level, 1)
            try:
                return _snap(dump(mode="json"), level, depth + 1, seen)
            except TypeError:
                return _snap(dump(), level, depth + 1, seen)
        if dataclasses.is_dataclass(v) and not isinstance(v, type):
            _raise_level(level, 1)
            return {f.name: _snap(getattr(v, f.name), level, depth + 1, seen) for f in dataclasses.fields(v)}
        if isinstance(v, Mapping):
            _raise_level(level, 1)
            return _snap_map(v, level, depth, seen)
        if isinstance(v, tuple):
            _raise_level(level, 1)
            return [_snap(x, level, depth + 1, seen) for x in v]
        if isinstance(v, set | frozenset):
            _raise_level(level, 1)
            items = [_snap(x, level, depth + 1, seen) for x in v]
            return sorted(items, key=repr)
        if isinstance(v, dt.datetime | dt.date | dt.time):
            _raise_level(level, 1)
            return v.isoformat()
        if isinstance(v, uuid.UUID | pathlib.PurePath | decimal.Decimal):
            _raise_level(level, 1)
            return str(v)
    finally:
        seen.discard(id(v))
    _raise_level(level, 2)
    # Only the type is kept: calling an arbitrary __repr__ could be slow, have
    # side effects, or leak a client object's credentials.
    return {"$repr": f"<{t.__module__}.{t.__qualname__}>"}


def _snap_map(v: Mapping[Any, Any], level: list[int], depth: int, seen: set[int]) -> Any:
    out: dict[str, Any] = {}
    escape = False
    for k, x in v.items():
        if type(k) is not str:
            _raise_level(level, 1)
            k = str(k.value) if isinstance(k, enum.Enum) else str(k)
        if k in RESERVED:
            escape = True
        out[k] = _snap(x, level, depth + 1, seen)
    return {"$dict": [[k, x] for k, x in out.items()]} if escape else out


def restore(v: Any) -> Any:
    """Inverse of ``snapshot`` for ``exact`` values."""
    if isinstance(v, list):
        return [restore(x) for x in v]
    if isinstance(v, dict):
        if len(v) == 1:
            if "$bytes" in v:
                return base64.b64decode(v["$bytes"])
            if "$float" in v:
                return float(v["$float"])
            if "$dict" in v:
                return {k: restore(x) for k, x in v["$dict"]}
        return {k: restore(x) for k, x in v.items()}
    return v


def return_annotation(fn: Any) -> Any:
    """Resolved return annotation, or None when missing/unresolvable."""
    try:
        hint = get_type_hints(fn).get("return")
    except Exception:
        return None
    return None if hint in (None, Any) else hint


@functools.cache
def host_id() -> str:
    """Tells machines apart without recording the host name, which often contains a person's name."""
    return hashlib.sha256(f"faultline:{socket.gethostname()}".encode()).hexdigest()[:12]
