"""Datasets: the tasks an agent is evaluated on. Stored as JSON Lines or in the store."""

from __future__ import annotations

import importlib.resources
import json
from collections import Counter
from pathlib import Path
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)

from ..core.errors import ConfigError, NotFoundError
from ..storage.store import Store


class DatasetItem(BaseModel):
    """One task. Give ``expected``, ``rules``, both, or neither (then an experiment
    needs its own evaluator to decide success)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=256)
    input: Any = None
    expected: Any = None
    rules: list[Any] = Field(default_factory=list)
    """Rules in declarative form, see ``faultline.evaluation.load_rules``."""
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id", mode="before")
    @classmethod
    def _number_ids(cls, v: Any) -> Any:
        return str(v) if isinstance(v, int) and not isinstance(v, bool) else v

    @property
    def has_expected(self) -> bool:
        """``expected: null`` is an expectation; leaving it out is not."""
        return "expected" in self.model_fields_set

    @model_serializer(mode="wrap")
    def _keep_absence(self, handler: Any) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if not self.has_expected:
            data.pop("expected", None)
        return data


class Dataset(BaseModel):
    name: str = Field(min_length=1, max_length=256)
    description: str = ""
    items: list[DatasetItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self) -> Dataset:
        repeated = [i for i, n in Counter(x.id for x in self.items).items() if n > 1]
        if repeated:
            raise ValueError(f"item ids must be unique, repeated: {', '.join(repeated[:5])}")
        return self

    def get(self, item_id: str) -> DatasetItem:
        for item in self.items:
            if item.id == item_id:
                return item
        raise NotFoundError(f"Dataset {self.name!r} has no item {item_id!r}")


def load_jsonl(path: Path | str, *, name: str | None = None, description: str = "") -> Dataset:
    """One JSON object per line. Blank lines are skipped."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise NotFoundError(f"Cannot read dataset {path}: {exc.strerror}") from exc
    return _parse(text, name or path.stem, description, str(path))


def _parse(text: str, name: str, description: str, source: str) -> Dataset:
    items: list[DatasetItem] = []
    first_line: dict[str, int] = {}
    for number, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        where = f"{source}:{number}"
        try:
            item = DatasetItem.model_validate(json.loads(line))
        except ValidationError as exc:
            e = exc.errors()[0]
            raise ConfigError(f"{where}: {'.'.join(map(str, e['loc'])) or 'item'}: {e['msg']}") from None
        except ValueError as exc:
            raise ConfigError(f"{where}: not valid JSON: {exc}") from None
        if item.id in first_line:
            raise ConfigError(f"{where}: id {item.id!r} was already used on line {first_line[item.id]}")
        first_line[item.id] = number
        items.append(item)
    return Dataset(name=name, description=description, items=items)


def save_jsonl(dataset: Dataset, path: Path | str) -> Path:
    """Write the items. The name and description are not part of the format."""
    path = Path(path)
    lines = [json.dumps(i.model_dump(mode="json"), ensure_ascii=False) + "\n" for i in dataset.items]
    path.write_text("".join(lines), encoding="utf-8")
    return path


def save_to_store(dataset: Dataset, store: Store) -> str:
    """Create the dataset, or replace the one with the same name."""
    rows = [(i.id, i.model_dump(mode="json")) for i in dataset.items]
    return store.save_dataset(dataset.name, rows, {"description": dataset.description})


def load_from_store(store: Store, name: str) -> Dataset:
    items = store.dataset_items(name)
    info = store.list_documents("datasets", name=name)[0]["data"]
    return Dataset(name=name, description=info.get("description") or "", items=items)  # type: ignore[arg-type]


def load_dataset(name_or_path: str | Path, store: Store | None = None) -> Dataset:
    """Find a dataset: an existing file, then the store, then those that ship with
    FAULTLINE."""
    path = Path(name_or_path)
    if path.is_file() or path.suffix in (".jsonl", ".ndjson"):
        return load_jsonl(path)
    name = str(name_or_path)
    if store is not None:
        try:
            return load_from_store(store, name)
        except NotFoundError:
            pass
    bundled = {
        f.name.removesuffix(".jsonl"): f
        for f in importlib.resources.files(__name__).iterdir()
        if f.name.endswith(".jsonl")
    }
    if name in bundled:
        return _parse(bundled[name].read_text(encoding="utf-8"), name, "Bundled with FAULTLINE", name)
    stored = [r["name"] for r in store.list_documents("datasets")] if store else []
    known = sorted({*bundled, *stored})
    raise NotFoundError(
        f"No dataset {name!r}",
        hint=f"Known: {', '.join(known)}" if known else "Give the path of a .jsonl file.",
    )


__all__ = [
    "Dataset", "DatasetItem", "load_dataset", "load_from_store", "load_jsonl", "save_jsonl", "save_to_store",
]  # fmt: skip
