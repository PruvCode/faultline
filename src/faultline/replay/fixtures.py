"""Matching re-executed calls to recorded responses."""

from __future__ import annotations

import builtins
import threading
from dataclasses import dataclass
from typing import Any, Literal

from ..core.canonical import Normalizer, dumps
from ..core.errors import RecordedCallError, UnmatchedCallError
from ..core.models import BOUNDARY_KINDS, ErrorInfo, Span, Status, TraceBundle
from ..divergence.structural import Differ, IdMap, bundle_ids, ids_in
from ..sdk.context import BoundaryCall, Substitute
from ..security.redaction import CapturePolicy, contains_redaction

_EXCEPTIONS: dict[str, type[BaseException]] = {
    n: c for n, c in vars(builtins).items() if isinstance(c, type) and issubclass(c, Exception)
}


def register_exception(cls: type[Exception]) -> type[Exception]:
    """Let replay raise this class again where a recording contains it."""
    _EXCEPTIONS[cls.__name__] = cls
    return cls


@dataclass(frozen=True)
class MatchPolicy:
    mode: Literal["strict", "canonical"] = "canonical"
    """``strict``: byte-equal canonical JSON. ``canonical``: volatile fields are
    ignored and generated identifiers may be renamed consistently."""
    order: Literal["any", "sequential"] = "any"
    """``sequential``: calls must also arrive in recorded order within each task;
    calls that overlapped when recorded may arrive in any order."""
    volatile: tuple[str, ...] = ()
    """Extra field names or dotted paths to ignore."""

    def normalizer(self) -> Normalizer:
        return Normalizer.strict() if self.mode == "strict" else Normalizer().extended(self.volatile)


@dataclass
class Fixture:
    span: Span
    scope: tuple[str, ...]
    exact: str
    loose: str
    effects_before: frozenset[str]
    """Side effects that had completed when this call was recorded."""
    used: bool = False


@dataclass
class Match:
    fixture: Fixture
    how: Literal["exact", "canonical"]
    note: str | None = None


class FixtureSet:
    """Recorded boundary calls of one execution. Each is served at most once."""

    def __init__(
        self, bundle: TraceBundle, policy: MatchPolicy, capture: CapturePolicy, given: Any = None
    ) -> None:
        """``given`` is what the replayed agent receives. Its identifiers, like those
        in the recording, are real ones that must not pass as renamed."""
        self.policy, self.capture = policy, capture
        self.norm = policy.normalizer()
        self.ids = IdMap(known_a=bundle_ids(bundle) | ids_in(given))
        self.lock = threading.RLock()
        self.consumed_effects: set[str] = set()
        self.items: list[Fixture] = []
        effects: list[Span] = []
        for s in bundle.spans:
            if s.kind not in BOUNDARY_KINDS or s.status is Status.INTERRUPTED:
                continue
            before = frozenset(
                e.span_id for e in effects if e.end_seq is not None and e.end_seq < s.start_seq
            )
            scope = tuple(a.name for a in reversed(bundle.ancestors(s)) if a.kind in ("agent", "task"))
            self.items.append(Fixture(s, scope, dumps(s.input), dumps(self.norm(s.input)), before))
            if s.side_effect and s.status is Status.OK:
                effects.append(s)
        self.by_name: dict[tuple[str, str], list[Fixture]] = {}
        for f in self.items:
            self.by_name.setdefault((f.span.kind, f.span.name), []).append(f)

    def match(self, call: BoundaryCall) -> Match | None:
        """The recorded answer to this request, or None. Marks it as used."""
        with self.lock:
            inputs = self.capture.clean(call.inputs)  # recordings were redacted too
            exact = dumps(inputs)
            pool = [f for f in self.by_name.get((call.kind, call.name), ()) if not f.used]
            hits, how = [f for f in pool if f.exact == exact], "exact"
            if not hits and self.policy.mode == "canonical":
                loose, how = dumps(self.norm(inputs)), "canonical"
                # Equal after masking ids; now require the renaming to be consistent.
                hits = [f for f in pool if f.loose == loose and self._consistent(f.span.input, inputs)]
                # Ids inside longer text are not masked above.
                hits = hits or [f for f in pool[:1000] if self._consistent(f.span.input, inputs)]
            if self.policy.order == "sequential":
                hits = [f for f in hits if self._is_next(f)]
            if not hits:
                return None
            hits = [f for f in hits if f.scope == call.scope] or hits
            state = frozenset(self.consumed_effects)
            # The same read before and after a write has two answers: take the
            # one recorded in the state this replay has reached.
            current = [f for f in hits if f.effects_before == state]
            chosen = (current or hits)[0]
            note = None
            if not current:
                ahead = {f.span.name for f in self.items if f.span.span_id in chosen.effects_before ^ state}
                note = f"recorded in a different state: {', '.join(sorted(ahead))} had {'not ' if chosen.effects_before < state else ''}run"
            chosen.used = True
            if how == "canonical":
                Differ(self.norm, self.ids).diff(chosen.span.input, inputs)
            if chosen.span.side_effect and chosen.span.status is Status.OK:
                self.consumed_effects.add(chosen.span.span_id)
            return Match(chosen, how, note)  # type: ignore[arg-type]

    def _consistent(self, recorded: Any, live: Any) -> bool:
        trial = IdMap(dict(self.ids.fwd), dict(self.ids.rev), self.ids.known_a)
        return not Differ(self.norm, trial).diff(recorded, live)

    def _is_next(self, f: Fixture) -> bool:
        for g in self.items:
            if g is f:
                return True
            overlapped = g.span.end_seq is None or g.span.end_seq > f.span.start_seq
            if not g.used and g.scope == f.scope and not overlapped:
                return False
        return False

    def unmatched(self, call: BoundaryCall) -> UnmatchedCallError:
        with self.lock:
            named = self.by_name.get((call.kind, call.name), [])
            left = [f for f in named if not f.used]
            if not named:
                why = f"the recording contains no call to {call.name!r}"
            elif not left:
                why = f"all {len(named)} recorded calls to {call.name!r} have already been used"
            else:
                d = Differ(self.norm, IdMap(known_a=self.ids.known_a)).diff(
                    left[0].span.input, self.capture.clean(call.inputs)
                )
                fields = ", ".join(x.path for x in d[:4])
                why = (
                    f"the request differs from the recorded one in: {fields}"
                    if fields
                    else "it arrived out of recorded order"
                )
            return UnmatchedCallError(
                f"No recorded response for {call.kind.value} {call.name!r}: {why}.",
                hint="If the difference is only noise, add the field to match.volatile. If it is a real change, run a counterfactual replay.",
                name=call.name,
            )

    def unused(self) -> list[Span]:
        return [f.span for f in self.items if not f.used]


def as_substitute(s: Span, call: BoundaryCall, how: str) -> Substitute:
    return Substitute(
        value=s.output, fidelity=s.output_fidelity, stream=s.output if s.streamed and isinstance(s.output, list) else None,
        error=rebuild_error(s.error, call) if s.status is Status.ERROR and s.error else None,
        provenance={"replay_source": how, "fixture_span": s.span_id},
    )  # fmt: skip


def rebuild_error(e: ErrorInfo, call: BoundaryCall) -> BaseException:
    """Only builtin, registered, or locally handled classes are raised. A class
    name found in trace data is never imported."""
    cls = _EXCEPTIONS.get(e.type) or next((c for c in call.exceptions if c.__name__ == e.type), None)
    if cls is not None:
        exc = cls.__new__(cls)
        exc.args = (e.message,)
        return exc
    return RecordedCallError(e.type, e.message)


def is_redacted(s: Span) -> bool:
    return contains_redaction(s.output)
