"""An isolated place for an agent to act on: files, a database, a clock, randomness."""

from __future__ import annotations

import copy
import datetime as dt
import random
import shutil
import sqlite3
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any

from ..core.errors import ConfigError, PermissionDeniedError

DEFAULT_START = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
_DB = "fixture.db"


class Clock:
    """Time that moves only when told to. Pass it to code instead of ``time``."""

    def __init__(self, start: dt.datetime = DEFAULT_START) -> None:
        if start.tzinfo is None:
            raise ConfigError("The sandbox clock needs a timezone-aware start time")
        self._now = start

    def now(self) -> dt.datetime:
        return self._now

    def time(self) -> float:
        return self._now.timestamp()

    def advance(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("time cannot go backwards")
        self._now += dt.timedelta(seconds=seconds)

    sleep = advance


@dataclass(frozen=True)
class SandboxState:
    files: dict[str, bytes]
    database: bytes
    now: dt.datetime
    rng: tuple[Any, ...]
    config: dict[str, Any]


class Sandbox:
    """Use as a context manager; everything it made is deleted at the end.

    ``schema`` is a SQL script and ``rows`` maps table names to records. The
    working directory, the global random state and the system clock are never
    touched: use ``path``, ``rng`` and ``clock``. This keeps fixtures apart; it
    is not a security boundary for untrusted code.
    """

    root: Path

    def __init__(
        self,
        *,
        files: Mapping[str, str | bytes] | None = None,
        schema: str | None = None,
        rows: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
        config: Mapping[str, Any] | None = None,
        start: dt.datetime = DEFAULT_START,
        seed: int = 0,
    ) -> None:
        self._files, self._schema, self._rows = dict(files or {}), schema, dict(rows or {})
        self.config: dict[str, Any] = copy.deepcopy(dict(config or {}))
        self.clock = Clock(start)
        self.rng = random.Random(seed)  # noqa: S311
        self._connections: list[sqlite3.Connection] = []

    def __enter__(self) -> Sandbox:
        self.root = Path(tempfile.mkdtemp(prefix="faultline-sandbox-")).resolve()
        try:
            for name, content in self._files.items():
                self.write(name, content)
            if self._schema or self._rows:
                self._load_database()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(
        self, et: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.close()

    def close(self) -> None:
        for db in self._connections:
            db.close()
        self._connections.clear()
        shutil.rmtree(self.root, ignore_errors=True)

    # -- files -----------------------------------------------------------------

    def path(self, name: str | Path) -> Path:
        """An absolute path inside the sandbox. Anything outside is refused."""
        full = (self.root / name).resolve()
        if not full.is_relative_to(self.root):
            raise PermissionDeniedError(f"{str(name)!r} is outside the sandbox")
        return full

    def write(self, name: str | Path, content: str | bytes) -> Path:
        full = self.path(name)
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(content.encode() if isinstance(content, str) else content)
        return full

    def read(self, name: str | Path) -> str:
        return self.path(name).read_text(encoding="utf-8")

    # -- database ----------------------------------------------------------------

    @property
    def db_path(self) -> Path:
        return self.root / _DB

    def connect(self) -> sqlite3.Connection:
        """A connection to the fixture database, closed with the sandbox."""
        db = sqlite3.connect(self.db_path, check_same_thread=False)
        db.row_factory = sqlite3.Row
        self._connections.append(db)
        return db

    def query(self, sql: str, params: Sequence[Any] | Mapping[str, Any] = ()) -> list[dict[str, Any]]:
        """Run one statement, commit, and return the rows."""
        db = sqlite3.connect(self.db_path)
        try:
            db.row_factory = sqlite3.Row
            with db:
                return [dict(r) for r in db.execute(sql, params)]
        finally:
            db.close()

    def _load_database(self) -> None:
        db = sqlite3.connect(self.db_path)
        try:
            db.executescript(self._schema or "")
            with db:
                for table, records in self._rows.items():
                    for record in records:
                        columns = ", ".join(map(_quoted, record))
                        marks = ", ".join("?" * len(record))
                        sql = f"INSERT INTO {_quoted(table)} ({columns}) VALUES ({marks})"  # noqa: S608
                        db.execute(sql, list(record.values()))
        except sqlite3.Error as exc:
            raise ConfigError(f"The sandbox database could not be created: {exc}") from exc
        finally:
            db.close()

    # -- snapshots ------------------------------------------------------------------

    def snapshot(self) -> SandboxState:
        """Copy everything: files, committed database content, clock, rng, config."""
        files = {
            str(p.relative_to(self.root)): p.read_bytes()
            for p in sorted(self.root.rglob("*"))
            if p.is_file() and not p.is_symlink() and not self._is_database(p)
        }
        database = b""
        if self.db_path.exists():
            db = sqlite3.connect(self.db_path)
            try:
                database = db.serialize()
            finally:
                db.close()
        return SandboxState(
            files, database, self.clock.now(), self.rng.getstate(), copy.deepcopy(self.config)
        )

    def restore(self, state: SandboxState) -> None:
        """Go back to a snapshot. Open connections stay usable and see the old data."""
        for p in sorted(self.root.rglob("*"), reverse=True):
            if self._is_database(p):
                continue
            if p.is_dir() and not p.is_symlink():
                p.rmdir()
            else:
                p.unlink()
        for name, content in state.files.items():
            self.write(name, content)
        if state.database:
            for open_db in self._connections:
                open_db.rollback()
            source, target = sqlite3.connect(":memory:"), sqlite3.connect(self.db_path)
            try:
                source.deserialize(state.database)
                source.backup(target)
            finally:
                source.close()
                target.close()
        elif self.db_path.exists():
            self.db_path.unlink()
        self.clock._now = state.now
        self.rng.setstate(state.rng)
        self.config = copy.deepcopy(state.config)

    def _is_database(self, p: Path) -> bool:
        return p.parent == self.root and p.name.startswith(_DB)


def _quoted(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'
