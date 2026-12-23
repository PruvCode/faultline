"""Content-addressed blob store on the local filesystem."""

from __future__ import annotations

import contextlib
import hashlib
import lzma
import os
import re
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..core.errors import LimitExceededError, NotFoundError, StorageError

Compression = Literal["none", "zlib", "lzma"]
_SHA = re.compile(r"[0-9a-f]{64}")
_MIN_COMPRESS = 256


@dataclass(frozen=True)
class ArtifactInfo:
    sha256: str
    size: int
    stored_size: int
    compression: str
    media_type: str


class ArtifactStore:
    def __init__(self, root: Path, compression: Compression = "zlib") -> None:
        self.root = root
        self.compression: Compression = compression

    def path(self, sha: str) -> Path:
        # The digest is the only externally supplied path component.
        if not _SHA.fullmatch(sha):
            raise StorageError(f"Invalid artifact id: {sha[:80]!r}")
        return self.root / sha[:2] / sha[2:]

    def put(self, data: bytes, media_type: str = "application/octet-stream") -> ArtifactInfo:
        sha = hashlib.sha256(data).hexdigest()
        target = self.path(sha)
        if target.exists():
            with target.open("rb") as f:
                head = f.read(1)
            return ArtifactInfo(sha, len(data), target.stat().st_size, _CODES.get(head, "none"), media_type)
        comp: Compression = self.compression if len(data) >= _MIN_COMPRESS else "none"
        body = _compress(data, comp)
        if len(body) >= len(data):
            comp, body = "none", data
        blob = _HEAD[comp] + body
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
            os.replace(tmp, target)  # atomic: readers never see a partial blob
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
            raise
        return ArtifactInfo(sha, len(data), len(blob), comp, media_type)

    def get(self, sha: str, *, max_bytes: int = 256 * 1024 * 1024) -> bytes:
        try:
            blob = self.path(sha).read_bytes()
        except FileNotFoundError:
            raise NotFoundError(f"Artifact {sha[:12]} is missing from {self.root}") from None
        data = _decompress(blob[1:], _CODES.get(blob[:1], "none"), max_bytes)
        if hashlib.sha256(data).hexdigest() != sha:
            raise StorageError(f"Artifact {sha[:12]} is corrupt: its content does not match its hash")
        return data

    def delete(self, sha: str) -> None:
        self.path(sha).unlink(missing_ok=True)


_HEAD: dict[str, bytes] = {"none": b"\x00", "zlib": b"\x01", "lzma": b"\x02"}
_CODES = {v: k for k, v in _HEAD.items()}


def _compress(data: bytes, how: Compression) -> bytes:
    return zlib.compress(data, 6) if how == "zlib" else lzma.compress(data) if how == "lzma" else data


def _decompress(body: bytes, how: str, max_bytes: int) -> bytes:
    if how == "none":
        out, more = body[: max_bytes + 1], len(body) > max_bytes
    else:
        d = zlib.decompressobj() if how == "zlib" else lzma.LZMADecompressor()
        try:
            out = d.decompress(body, max_bytes + 1)
        except (zlib.error, lzma.LZMAError) as e:
            raise StorageError(f"Artifact cannot be decompressed: {e}") from e
        more = len(out) > max_bytes
    if more:
        raise LimitExceededError(f"Artifact expands beyond the {max_bytes} byte limit")
    return out
