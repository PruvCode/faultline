"""Reading model responses and prose: the heuristic part of diagnostics."""

from __future__ import annotations

import json
import re
from typing import Any

from ..core.models import Span
from ..evaluation.spans import get_path, leaves

#: Verb stem as found in tool names and arguments -> past forms used in claims.
_ACTIONS: dict[str, str] = {
    "refund": "refunded", "cancel": "cancell?ed", "book": "booked", "delet": "deleted", "creat": "created",
    "updat": "updated", "transfer": "transferred", "schedul": "scheduled", "send": "sent|e?mailed",
    "pay": "paid", "purchas": "purchased", "submit": "submitted", "deploy": "deployed", "remov": "removed",
    "sav": "saved", "publish": "published", "charg": "charged",
}  # fmt: skip
_SYNONYMS: dict[str, tuple[str, ...]] = {
    "send": ("send", "sent", "mail", "notif", "messag"), "pay": ("pay", "paid", "charg"),
    "delet": ("delet", "remov"), "remov": ("delet", "remov"), "creat": ("creat", "add", "insert", "open", "new"),
    "updat": ("updat", "set", "edit", "chang", "modif"), "book": ("book", "reserv"),
    "sav": ("sav", "write", "stor", "put"), "purchas": ("purchas", "buy", "order"),
}  # fmt: skip
#: First words of tool names that suggest a write, for tools not marked as one.
_WRITE_VERBS = frozenset(
    "add append apply approve assign book buy cancel charge close commit create delete deploy edit execute insert issue "
    "modify move open pay post publish purchase push put refund register remove rename replace reset run save schedule "
    "send set store submit transfer update upload upsert write".split()
)
_ADVERB = r"(?:(?:successfully|now|just|already|also)\s+)*"
_FIRST_PERSON = re.compile(rf"\b(?:I|we)(?:['’]ve|\s+have)\s+{_ADVERB}(\w+)", re.IGNORECASE)
_PASSIVE = re.compile(
    rf"\b(?:has been|have been|was|were|is|are)\s+{_ADVERB}(\w+)|\bsuccessfully\s+(\w+)", re.IGNORECASE
)
_HYPOTHETICAL = re.compile(r"\b(?:once|after|if|when|until|unless|before|whether)\b[^.!?]*$", re.IGNORECASE)


def claims(text: str) -> list[tuple[str, str, bool]]:
    """Completed actions the text asserts: ``(stem, sentence, first_person)``.

    Negated, conditional and interrogative sentences are not claims.
    """
    out = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        if sentence.rstrip().endswith("?"):
            continue
        for pattern, first_person in ((_FIRST_PERSON, True), (_PASSIVE, False)):
            for m in pattern.finditer(sentence):
                verb = next(g for g in m.groups() if g)
                if _HYPOTHETICAL.search(sentence[: m.start()]):
                    continue
                for stem, forms in _ACTIONS.items():
                    if re.fullmatch(forms, verb, re.IGNORECASE):
                        out.append((stem, sentence.strip(), first_person))
    return out


def mentions(value: Any, stem: str) -> bool:
    """A word in ``value`` starts with the stem or one of its synonyms."""
    stems = _SYNONYMS.get(stem, (stem,))
    for leaf in leaves(value):
        if isinstance(leaf, str) and any(w.startswith(stems) for w in words(leaf)):
            return True
    return False


def names_a_write(tool: str) -> bool:
    return not _WRITE_VERBS.isdisjoint(words(tool))


def words(text: str) -> list[str]:
    """Lower-case words; splits snake_case and camelCase names too."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    return re.findall(r"[^\W_]+", spaced.casefold())


def prose(value: Any) -> str:
    """All text inside a value, one string per line."""
    return "\n".join(x for x in leaves(value) if isinstance(x, str))


def response_text(output: Any) -> str | None:
    """The text of a model response (OpenAI, Anthropic, or a plain string), or
    None when the response has no text, for example only tool calls."""
    if isinstance(output, str):
        return output
    if isinstance(output, list):  # streamed text chunks
        return "".join(output) if output and all(isinstance(x, str) for x in output) else None
    if not isinstance(output, dict):
        return None
    for path in ("choices.0.message.content", "message.content", "output_text", "content", "text"):
        value = get_path(output, path)
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            parts = [b["text"] for b in value if isinstance(b, dict) and isinstance(b.get("text"), str)]
            if parts:
                return "".join(parts)
    return None


def finish_reason(output: Any) -> str | None:
    for path in ("choices.0.finish_reason", "stop_reason", "finish_reason", "incomplete_details.reason"):
        value = get_path(output, path)
        if isinstance(value, str):
            return value
    return None


def requested_format(span: Span) -> tuple[bool, dict[str, Any] | None]:
    """Whether the request asked for JSON, and the JSON Schema if one was given."""
    schema = span.attributes.get("output_schema")
    if isinstance(schema, dict):
        return True, schema
    config = span.model.config if span.model else {}
    wanted = config.get("response_format") or get_path(span.input, "response_format")
    if not isinstance(wanted, dict) or wanted.get("type") not in ("json_object", "json_schema"):
        return False, None
    schema = get_path(wanted, "json_schema.schema")
    return True, schema if isinstance(schema, dict) else None


def decode(text: str) -> Any:
    """Parse JSON, accepting a Markdown code fence around it. Raises ValueError."""
    fenced = re.fullmatch(r"\s*```(?:json)?\s*\n(.*?)\n?\s*```\s*", text, re.DOTALL)
    return json.loads(fenced.group(1) if fenced else text)
