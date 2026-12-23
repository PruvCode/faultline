"""What a rule is, how it is configured, and how rules are run on a trace."""

from __future__ import annotations

import difflib
import functools
import inspect
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, ParamSpec

from pydantic import ValidationError, validate_call

from ..core.errors import ConfigError
from ..core.models import EvaluationResult, RuleResult, TraceBundle
from ..core.values import snapshot
from ..storage.store import Store

P = ParamSpec("P")
Check = Callable[[TraceBundle], RuleResult]


@dataclass(frozen=True)
class Rule:
    """One yes/no question about a recorded execution."""

    name: str
    args: dict[str, Any]
    run: Check = field(compare=False, repr=False)

    def check(self, bundle: TraceBundle) -> RuleResult:
        try:
            result = self.run(bundle)
        except Decided as d:
            result = d.result
        except Exception as exc:
            result = RuleResult(rule="", status="error", message=f"{type(exc).__name__}: {exc}")
        return result.model_copy(update={"rule": self.name})

    def to_config(self) -> Any:
        """The declarative form: ``load_rules([rule.to_config()])`` rebuilds it."""
        spec = REGISTRY[self.name]
        args = {k: _reference(v) if callable(v) else v for k, v in self.args.items()}
        if not args:
            return self.name
        if len(args) == 1 and spec.first in args:
            value = args[spec.first]
            if not isinstance(value, dict | list | None) or (
                isinstance(value, list) and list in spec.literal
            ):
                return {self.name: value}
        return {self.name: args}


class Decided(Exception):  # noqa: N818 - control flow, not an error
    """Ends a check early with a result."""

    def __init__(self, result: RuleResult) -> None:
        self.result = result


def verdict(
    status: Literal["pass", "fail", "unknown"], message: str, *, expected: Any = None, measured: Any = None,
    spans: Iterable[Any] = (),
) -> RuleResult:  # fmt: skip
    return RuleResult(
        rule="", status=status, message=message, expected=expected, measured=measured,
        span_ids=[s.span_id for s in spans],
    )  # fmt: skip


@dataclass(frozen=True)
class _Spec:
    build: Callable[..., Rule]
    signature: inspect.Signature
    literal: tuple[type, ...]
    doc: str

    @property
    def first(self) -> str:
        return next(iter(self.signature.parameters), "")

    def arguments(self, value: Any) -> tuple[list[Any], dict[str, Any]]:
        """Map a YAML value onto the factory's parameters."""
        params = self.signature.parameters
        if isinstance(value, Mapping):
            if dict in self.literal and not (self.first in value and value.keys() <= params.keys()):
                return [value], {}
            for k in value:
                if k not in params:
                    raise ConfigError(f"has no argument {k!r}", hint=suggest(str(k), params))
            return [], dict(value)
        if isinstance(value, list) and list not in self.literal:
            return value, {}
        if value is None and type(None) not in self.literal:
            return [], {}
        return [value], {}


REGISTRY: dict[str, _Spec] = {}


def rule(*, literal: tuple[type, ...] = ()) -> Callable[[Callable[P, Check]], Callable[P, Rule]]:
    """Turn ``factory(args) -> check`` into a registered ``factory(args) -> Rule``.

    ``literal`` lists the YAML types that are the first argument's value itself
    rather than a list or mapping *of* arguments.
    """

    def decorate(factory: Callable[P, Check]) -> Callable[P, Rule]:
        name = factory.__name__
        signature = inspect.signature(factory)
        validated = validate_call(factory)

        @functools.wraps(factory)
        def build(*args: P.args, **kwargs: P.kwargs) -> Rule:
            usage = f"{name}{_shown(signature)}"
            try:
                bound = signature.bind(*args, **kwargs)
                run = validated(*args, **kwargs)
            except ValidationError as exc:
                problems = "; ".join(
                    f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}" for e in exc.errors()
                )
                raise ConfigError(f"Rule {name!r}: {problems}", hint=f"Usage: {usage}") from None
            except TypeError as exc:
                raise ConfigError(f"Rule {name!r}: {exc}", hint=f"Usage: {usage}") from None
            given = {
                k: v if callable(v) else snapshot(v)[0]
                for k, v in bound.arguments.items()
                if signature.parameters[k].default is inspect.Parameter.empty
                or v != signature.parameters[k].default
            }
            return Rule(name, given, run)

        REGISTRY[name] = _Spec(build, signature, literal, inspect.getdoc(factory) or "")
        return build

    return decorate


def _shown(signature: inspect.Signature) -> str:
    params = [p.replace(annotation=p.empty) for p in signature.parameters.values()]
    return str(inspect.Signature(params))


def _reference(fn: Any) -> str:
    name = getattr(fn, "__qualname__", "")
    if not name.isidentifier() or name == "<lambda>":
        raise ConfigError(
            f"{name or fn!r} cannot be written to a config file",
            hint="Use a function defined at module level.",
        )
    return f"{fn.__module__}:{name}"


def suggest(name: str, known: Iterable[str]) -> str:
    options = sorted(known)
    close = difflib.get_close_matches(name, options, n=2, cutoff=0.5)
    return f"Did you mean {' or '.join(close)}?" if close else f"Known: {', '.join(options)}"


def load_rules(items: Sequence[Any], *, allow_python: bool = False) -> list[Rule]:
    """Build rules from their declarative form, as written in YAML or JSON.

    ``python`` rules import and run code named by the file, so they are refused
    unless the caller trusts the file and passes ``allow_python=True``.
    """
    if isinstance(items, str | Mapping):
        raise ConfigError("Rules must be a list", hint="Write each rule as a list item: '- max_tokens: 5000'")
    return [_parse(item, i, allow_python) for i, item in enumerate(items, 1)]


def _parse(item: Any, position: int, allow_python: bool) -> Rule:
    if isinstance(item, Rule):
        return item
    where = f"Rule #{position}"
    if isinstance(item, str):
        name, value, given = item, None, False
    elif isinstance(item, Mapping) and len(item) == 1:
        ((name, value),) = item.items()
        given = True
    else:
        raise ConfigError(
            f"{where} must be a name or a single 'name: arguments' pair, got {item!r}",
            hint="Check the indentation: arguments belong one level below the rule name.",
        )
    spec = REGISTRY.get(name)
    if spec is None:
        raise ConfigError(f"{where}: unknown rule {name!r}", hint=suggest(str(name), REGISTRY))
    if name == "python" and not allow_python:
        raise ConfigError(
            f"{where}: 'python' rules run code and are not allowed in this configuration",
            hint="Pass allow_python=True if you trust this file.",
        )
    try:
        args, kwargs = spec.arguments(value) if given else ([], {})
        return spec.build(*args, **kwargs)
    except ConfigError as exc:
        prefix = "" if exc.message.startswith("Rule ") else f"{name!r} "
        raise ConfigError(f"{where}: {prefix}{exc.message}", hint=exc.hint) from None


def rule_catalog() -> list[dict[str, str]]:
    return [
        {"name": name, "signature": f"{name}{_shown(s.signature)}", "doc": s.doc}
        for name, s in sorted(REGISTRY.items())
    ]


def evaluate(
    trace_id: str | None = None,
    rules: Sequence[Any] = (),
    *,
    bundle: TraceBundle | None = None,
    store: Store | None = None,
    save: bool = False,
) -> EvaluationResult:
    """Check an execution, given by reference or as a loaded bundle.

    ``rules`` holds ``Rule`` objects or their declarative form. The evaluation
    passes only if every rule passes; "unknown" is not a pass.
    """
    if (trace_id is None) == (bundle is None):
        raise ConfigError("Give either a trace id or bundle=, not both or neither")
    checks = load_rules(rules)
    if store is None and (bundle is None or save):
        from ..sdk.runtime import runtime

        runtime.flush()
        store = runtime.store
    if bundle is None:
        assert store is not None and trace_id is not None
        bundle = store.load(trace_id)
    results = [r.check(bundle) for r in checks] or [
        RuleResult(rule="rules", status="unknown", message="No rules were given, so nothing was checked")
    ]
    result = EvaluationResult(
        trace_id=bundle.trace.trace_id, passed=all(r.status == "pass" for r in results), results=results
    )
    if save:
        assert store is not None
        store.save_evaluation(result)
    return result
