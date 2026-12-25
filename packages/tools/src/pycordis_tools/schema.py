"""Describes the parameters of a function as a JSON Schema, and checks the values for them."""

from __future__ import annotations

import dataclasses
import enum
import inspect
import math
import re
import types
import typing
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

# Title of a section in a docstring.
_SECTION = re.compile(r"(Args|Arguments|Parameters|Returns?|Raises|Yields):\s*")
# First line of a parameter in a docstring, such as `days (int): number of days.`
_PARAMETER = re.compile(r"(\w+)(?: \([^)]*\))?:\s*(.*)")
# Start of a line that must not be joined with the one above it.
_LIST_ITEM = re.compile(r"\s|[-*] |\d+[.)] ")
# Types that JSON knows, apart from lists and maps.
_SCALARS = (str, int, float, bool, type(None))


class InvalidValue(ValueError):
    """A value that a tool does not accept. The message names its place."""


@dataclass(frozen=True)
class _Kind:
    """A type of a parameter: its JSON Schema, and a function `convert(value, path)` that checks a value."""

    # Description for the caller.
    schema: dict[str, Any]
    # Returns the value for the function, or raises `InvalidValue`.
    convert: Callable[[Any, str], Any]


@dataclass(frozen=True)
class Signature:
    """What is known about a function."""

    # Text of the docstring without its sections.
    description: str
    # JSON Schema of the map of values.
    schema: dict[str, Any]
    # Returns the arguments for a map of values, or raises `InvalidValue`.
    convert: Callable[[Any], dict[str, Any]]


def to_plain(value: Any) -> Any:
    """Convert a result to maps, lists and simple values, which can be written as JSON.

    Args:
        value: any object. Data classes, enumerations and tuples are converted.

    Raises:
        TypeError: if the value has another type.
    """
    if isinstance(value, enum.Enum):
        return to_plain(value.value)
    if isinstance(value, float) and not math.isfinite(value):
        raise TypeError(f"{value} cannot be written as JSON")
    if isinstance(value, _SCALARS):
        return value
    if isinstance(value, (list, tuple)):
        return [to_plain(item) for item in value]
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise TypeError("a map with keys other than texts cannot be written as JSON")
        return {str(key): to_plain(item) for key, item in value.items()}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {field.name: to_plain(getattr(value, field.name)) for field in dataclasses.fields(value)}
    raise TypeError(f"an object of type {type(value).__name__} cannot be written as JSON")


def _fail(path: str, problem: str) -> typing.NoReturn:
    """Refuse a value.

    Args:
        path: place of the value, empty for the whole map.
        problem: what is wrong.
    """
    raise InvalidValue(f'"{path}" {problem}' if path else f"the values: {problem}")


def _simple(name: str, title: str, accept: Callable[[Any], bool], change: Callable[[Any], Any] = lambda value: value) -> _Kind:
    """Describe a type without parts.

    Args:
        name: name of the type in JSON Schema.
        title: name of the type in messages.
        accept: returns whether a value has this type.
        change: converts an accepted value.
    """

    def convert(value: Any, path: str) -> Any:
        """Check `value` at `path`."""
        return change(value) if accept(value) else _fail(path, f"must be {title}")

    return _Kind({"type": name}, convert)


def _is_number(value: Any) -> bool:
    """Return whether `value` is a finite number that fits into a float."""
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


# Types without parts.
_SIMPLE = {
    str: _simple("string", "a text", lambda value: isinstance(value, str)),
    # JSON does not tell 2 from 2.0
    int: _simple("integer", "an integer", lambda value: type(value) is int or (_is_number(value) and value == int(value)), int),
    float: _simple("number", "a number", _is_number, float),
    bool: _simple("boolean", "true or false", lambda value: isinstance(value, bool)),
    type(None): _simple("null", "null", lambda value: value is None),
    Any: _Kind({}, lambda value, path: value),
}


def _choice(choices: list[tuple[Any, Any]]) -> _Kind:
    """Describe a type with fixed values.

    Args:
        choices: pairs of the value in JSON and the value for the function.
    """
    if not choices or not all(type(plain) in _SCALARS for plain, _ in choices):
        raise TypeError("only texts, numbers, booleans and null can be choices")

    def convert(value: Any, path: str) -> Any:
        """Find `value` at `path`; `True` is not 1."""
        for plain, result in choices:
            if type(plain) is type(value) and plain == value:
                return result
        _fail(path, f"must be one of {', '.join(str(plain) for plain, _ in choices)}")

    return _Kind({"enum": [plain for plain, _ in choices]}, convert)


def _list(item: _Kind) -> _Kind:
    """Describe a list.

    Args:
        item: type of the items.
    """

    def convert(value: Any, path: str) -> list[Any]:
        """Check `value` at `path` with all its items."""
        if not isinstance(value, list):
            _fail(path, "must be a list")
        return [item.convert(part, f"{path}.{index}") for index, part in enumerate(value)]

    return _Kind({"type": "array", "items": item.schema} if item.schema else {"type": "array"}, convert)


def _map(item: _Kind) -> _Kind:
    """Describe a map whose keys are texts.

    Args:
        item: type of the values.
    """

    def convert(value: Any, path: str) -> dict[str, Any]:
        """Check `value` at `path` with all its entries."""
        if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
            _fail(path, "must be a map")
        return {key: item.convert(part, f"{path}.{key}") for key, part in value.items()}

    return _Kind({"type": "object", "additionalProperties": item.schema} if item.schema else {"type": "object"}, convert)


def _union(options: list[_Kind]) -> _Kind:
    """Describe a choice of types.

    Args:
        options: the possible types.
    """
    # Types other than null, one of which explains a mistake best if it is the only one.
    concrete = [option for option in options if option is not _SIMPLE[type(None)]]

    def convert(value: Any, path: str) -> Any:
        """Check `value` at `path`; a type that keeps the value unchanged is preferred."""
        # Values accepted by the options.
        results = []
        for option in options:
            try:
                results.append(option.convert(value, path))
            except InvalidValue:
                if len(concrete) == 1 and option is concrete[0] and value is not None:
                    raise
        if not results:
            _fail(path, "has none of the possible types")
        return next((result for result in results if type(result) is type(value)), results[0])

    return _Kind({"anyOf": [option.schema for option in options]}, convert)


def _describe_type(annotation: Any, outer: tuple[Any, ...]) -> _Kind:
    """Describe a type.

    Args:
        annotation: type, without unresolved names.
        outer: types that contain this one, to notice a type that contains itself.
    """
    if annotation is None:
        annotation = type(None)
    if any(annotation is item for item in outer):
        raise TypeError(f"{annotation} contains itself, which is not supported")
    if annotation in _SIMPLE:
        return _SIMPLE[annotation]
    if isinstance(annotation, typing.TypeAliasType):
        return _describe_type(annotation.__value__, (*outer, annotation))
    # Generic type, such as `list`, and its parts.
    origin, parts = typing.get_origin(annotation) or annotation, typing.get_args(annotation)
    if origin is typing.Annotated:
        return _describe_type(parts[0], outer)
    if origin is typing.Literal:
        return _choice([(to_plain(part), part) for part in parts])
    if origin in (typing.Union, types.UnionType):
        return _union([_describe_type(part, outer) for part in parts])
    if origin is list:
        return _list(_describe_type(parts[0] if parts else Any, outer))
    if origin is dict and (not parts or parts[0] is str):
        return _map(_describe_type(parts[1] if parts else Any, outer))
    if isinstance(annotation, type) and issubclass(annotation, enum.Enum):
        return _choice([(member.value, member) for member in annotation])
    if isinstance(annotation, type) and dataclasses.is_dataclass(annotation):
        return _object(annotation, (*outer, annotation))
    raise TypeError(f"the type {annotation} is not supported")


def _object(function: Callable[..., Any], outer: tuple[Any, ...] = ()) -> _Kind:
    """Describe the parameters of a function, or of a data class.

    Args:
        function: function or data class.
        outer: data classes that contain this one, including itself.
    """
    # Parameters by name.
    parameters = inspect.signature(function).parameters
    # What messages call the function.
    title = f"{function.__qualname__}({', '.join(parameters)})"
    try:
        # Types of the parameters.
        hints = typing.get_type_hints(function, include_extras=True)
    except Exception as error:
        raise TypeError(f"cannot resolve the types of {title}: {error}") from error
    # Descriptions in the docstring; that of a data class describes no parameters.
    texts = {} if outer else _parse_docstring(function)[1]
    # Types of the parameters, their descriptions for the caller, and the names of those without a default.
    kinds, properties, required = {}, {}, []
    for name, parameter in parameters.items():
        if parameter.kind not in (parameter.POSITIONAL_OR_KEYWORD, parameter.KEYWORD_ONLY):
            raise TypeError(f'parameter "{name}" of {title} cannot be given by name')
        if name not in hints:
            raise TypeError(f'parameter "{name}" of {title} has no type')
        try:
            kinds[name] = _describe_type(hints[name], outer)
        except TypeError as error:
            raise TypeError(f'parameter "{name}" of {title}: {error}') from error
        # A copy, since simple types are shared.
        schema = dict(kinds[name].schema)
        # Text next to the type, which comes before the docstring.
        notes = [item for item in getattr(hints[name], "__metadata__", ()) if isinstance(item, str)]
        # Description of the parameter.
        text = notes[0] if notes else texts.get(name)
        if text:
            schema["description"] = text
        if parameter.default is parameter.empty:
            required.append(name)
        else:
            try:
                schema["default"] = to_plain(parameter.default)
            except TypeError:
                pass  # the caller only learns that the parameter may be omitted
        properties[name] = schema

    def convert(value: Any, path: str) -> Any:
        """Check `value` at `path`, and create the data class."""
        if not isinstance(value, dict):
            _fail(path, "must be a map" if path else "expect a map")
        # Start of the places of the parts.
        prefix = f"{path}." if path else ""
        for name in value:
            if name not in kinds:
                _fail(f"{prefix}{name}", "is unknown")
        for name in required:
            if name not in value:
                _fail(f"{prefix}{name}", "is required")
        # Arguments of the function.
        arguments = {name: kinds[name].convert(part, f"{prefix}{name}") for name, part in value.items()}
        if not outer:
            return arguments
        try:
            return function(**arguments)
        except (TypeError, ValueError) as error:
            _fail(path, f"is refused: {error}")

    # Description of the map.
    schema = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        schema["required"] = required
    return _Kind(schema, convert)


def _parse_docstring(function: Callable[..., Any]) -> tuple[str, dict[str, str]]:
    """Return the description of a function, and those of its parameters.

    Args:
        function: function whose docstring may have a section `Args:`.
    """
    # Lines of the description, and lines of each parameter.
    lines: list[str] = []
    parameters: dict[str, list[str]] = {}
    # Section being read, its indentation, and its latest parameter.
    section, indent, name = "", 0, ""
    for line in (inspect.getdoc(function) or "").splitlines():
        # Title of a section, if this line is one.
        title = _SECTION.fullmatch(line)
        if title:
            section, indent, name = title[1], 0, ""
        elif line and not line[0].isspace():
            section = ""
        if not section:
            lines.append(line)
        elif section in ("Args", "Arguments", "Parameters") and line.strip() and not title:
            # Number of spaces before the text.
            depth = len(line) - len(line.lstrip())
            indent = indent or depth
            # First line of a parameter, if this line is one.
            start = _PARAMETER.fullmatch(line.strip()) if depth == indent else None
            if start:
                name = start[1]
                parameters[name] = [start[2]]
            elif name:
                parameters[name].append(line.strip())
    # Text in which each paragraph is one line, but lists keep their lines.
    text = ""
    for line in lines:
        text += line if not text or text.endswith("\n") else f"\n{line}" if not line or _LIST_ITEM.match(line) else f" {line}"
        text += "" if line else "\n"
    return text.strip(), {key: " ".join(part for part in value if part) for key, value in parameters.items()}


def describe_function(function: Callable[..., Any]) -> Signature:
    """Describe a function to those who call it with values from JSON.

    Args:
        function: function whose parameters all have supported types.

    Raises:
        TypeError: if a parameter cannot be described.
    """
    if not inspect.isroutine(function):
        raise TypeError(f"expect a function instead of {function!r}")
    # Parameters of the function.
    kind = _object(function)
    return Signature(_parse_docstring(function)[0], kind.schema, lambda values: kind.convert(values, ""))
