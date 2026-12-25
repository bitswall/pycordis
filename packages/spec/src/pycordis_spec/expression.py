"""Expressions in declarations, ported from upstream `packages/spec/src/expression.ts`."""

from __future__ import annotations

import math  # recognizes NaN
import os  # exposes the environment variables
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from types import CodeType
from typing import Any

from pycordis import Context

# Returns where the value at a path is written, such as `cordis.yml:3:5`, or `None`.
Locate = Callable[[Sequence[Any]], str | None]


@dataclass(slots=True, frozen=True)
class PyExpr:
    """A Python expression evaluated in the context of a declaration, written `!!py` in YAML."""

    # Source text of the expression.
    source: str


@dataclass(slots=True, frozen=True)
class RawValue:
    """A value whose nested expressions are not evaluated, written `!!raw` in YAML."""

    # The value, which is passed on by reference.
    value: Any


class _Scope(dict):
    """Global variables of an expression, which fall back to the services of a context."""

    def __init__(self, ctx: Context) -> None:
        """Create a scope.

        Args:
            ctx: context in which the expression is evaluated.
        """
        super().__init__(ctx=ctx)

    def __missing__(self, name: str) -> Any:
        """Look up a service, and then `env`; Python continues with the builtins."""
        # Context in which the expression is evaluated.
        ctx = self["ctx"]
        # Members of the context are only available through `ctx`, so that they do not hide builtins such as `set`.
        if name in ctx and not Context._is_member(name):
            return ctx[name]
        if name == "env":
            return os.environ
        raise KeyError(name)


@lru_cache(maxsize=1024)
def _compile(source: str) -> CodeType:
    """Compile an expression.

    Args:
        source: text of the expression.
    """
    return compile(source.strip(), "<cordis:expression>", "eval")


def evaluate(ctx: Context, source: str) -> Any:
    """Evaluate a Python expression.

    It can use the services available to the context, `ctx`, `env` (the
    environment variables) and the builtins. An expression is code: only load
    declarations that you trust.

    Args:
        ctx: context in which the expression is evaluated.
        source: text of the expression.
    """
    return eval(_compile(source), _Scope(ctx))  # noqa: S307 - expressions are code by design


def add_note(error: BaseException, note: str) -> None:
    """Attach a note to an error once.

    Args:
        error: error to annotate.
        note: text shown after the traceback.
    """
    if note not in getattr(error, "__notes__", ()):
        error.add_note(note)


def interpolate(ctx: Context, value: Any, path: tuple[Any, ...], locate: Locate | None = None) -> Any:
    """Evaluate the expressions nested in a value, and unwrap raw values without evaluating them.

    Args:
        ctx: context in which the expressions are evaluated.
        value: value that may contain expressions.
        path: position of the value within its declaration.
        locate: returns where a value is written, to describe errors.
    """
    if isinstance(value, RawValue):
        return value.value
    if isinstance(value, PyExpr):
        try:
            return evaluate(ctx, value.source)
        except Exception as error:
            # Where the expression is written, if known.
            location = locate(path) if locate is not None else None
            # Position of the expression within the declaration.
            label = ".".join(map(str, path))
            add_note(error, f"in the expression at {label}" + (f" ({location})" if location else ""))
            raise
    if isinstance(value, list):
        return [interpolate(ctx, item, (*path, index), locate) for index, item in enumerate(value)]
    if isinstance(value, dict):
        return {key: interpolate(ctx, item, (*path, key), locate) for key, item in value.items()}
    return value


def deep_equal(a: Any, b: Any) -> bool:
    """Compare two configurations, telling apart `1`, `1.0` and `True`.

    Args:
        a: first value.
        b: second value.
    """
    if a is b:
        return True
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(deep_equal(a[key], b[key]) for key in a)
    if isinstance(a, (list, tuple)):
        return len(a) == len(b) and all(map(deep_equal, a, b))
    if isinstance(a, RawValue):
        return deep_equal(a.value, b.value)
    if isinstance(a, float) and math.isnan(a):
        return math.isnan(b)
    try:
        return bool(a == b)
    except Exception:
        # Objects without a usable comparison, such as arrays, are different unless identical.
        return False
