"""Tests of the values that a tool accepts."""

import enum
from dataclasses import InitVar, dataclass, field
from typing import Annotated, Any, Literal

import pytest
from pycordis_tools.schema import InvalidValue, describe_function


class Color(enum.Enum):
    """A choice."""

    RED = "red"
    BLUE = "blue"


@dataclass
class Point:
    """A place."""

    x: int
    y: int = 0
    tags: list[str] = field(default_factory=list)


type Name = str


def example(city: Name, days: Annotated[int, "how many"] = 1, *, color: Color = Color.RED, at: Point | None = None):
    """Return the forecast
    of a city.

    It is never wrong.

    Args:
        city: name of
            the city.
        days: ignored, since the type has a description.

    Returns:
        a text.
    """


def test_description():
    """The description comes from the types and the docstring."""
    signature = describe_function(example)
    assert signature.description == "Return the forecast of a city.\n\nIt is never wrong."
    schema = signature.schema
    assert schema["type"] == "object" and schema["required"] == ["city"] and schema["additionalProperties"] is False
    properties = schema["properties"]
    assert properties["city"] == {"type": "string", "description": "name of the city."}
    assert properties["days"] == {"type": "integer", "description": "how many", "default": 1}
    assert properties["color"] == {"enum": ["red", "blue"], "default": "red"}
    point = properties["at"]["anyOf"][0]
    assert point["properties"]["x"] == {"type": "integer"} and point["required"] == ["x"]
    assert properties["at"]["anyOf"][1] == {"type": "null"} and properties["at"]["default"] is None


def test_values_are_converted():
    """Enumerations and data classes are created, and defaults are left to the function."""
    convert = describe_function(example).convert
    assert convert({"city": "Bern"}) == {"city": "Bern"}
    assert convert({"city": "Bern", "days": 2.0, "color": "blue", "at": {"x": 1}}) == {
        "city": "Bern", "days": 2, "color": Color.BLUE, "at": Point(1),
    }  # fmt: skip
    assert type(convert({"city": "", "days": 2.0})["days"]) is int


@pytest.mark.parametrize(("values", "message"), [
    ({}, "city"), ({"city": 1}, "city"), ({"city": "a", "days": "1"}, "days"), ({"city": "a", "days": True}, "days"),
    ({"city": "a", "days": 1.5}, "days"), ({"city": "a", "other": 1}, "other"), ({"city": "a", "color": "green"}, "red, blue"),
    ({"city": "a", "at": {"x": 1, "tags": ["b", 2]}}, "at.tags.1"), ({"city": "a", "at": {}}, "at"), ([], "map"),
])  # fmt: skip
def test_mistakes(values, message):
    """A mistake names its place, before the function runs."""
    with pytest.raises(InvalidValue, match=message):
        describe_function(example).convert(values)


def typed(annotation):
    """Return a function with one parameter of a type."""

    def function(value):
        """Do nothing."""

    function.__annotations__["value"] = annotation
    return function


@pytest.mark.parametrize(("annotation", "good", "bad"), [
    (float, [1, 1.5], [True, "1", float("nan")]), (bool, [True], [1, "true"]), (None, [None], [0]),
    (Literal["a", 1], ["a", 1], [True, "b"]), (list[int], [[], [1]], [(1,), ["a"]]), (list, [[1, "a"]], [{}]),
    (dict[str, int], [{"a": 1}], [{"a": "b"}, []]), (dict, [{"a": []}], [1]), (Any, [1, None, {"a": 1}], []),
    (int | str, [1, "1"], [1.5, None]),
])  # fmt: skip
def test_types(annotation, good, bad):
    """Each type accepts its values only."""
    convert = describe_function(typed(annotation)).convert
    for value in good:
        assert convert({"value": value}) == {"value": value}
    for value in bad:
        with pytest.raises(InvalidValue):
            convert({"value": value})


@dataclass
class Node:
    """A type that contains itself."""

    next: "Node | None" = None


def missing(value):
    """Lack a type."""


def variadic(*values: int):
    """Accept any number of values."""


@pytest.mark.parametrize("function", [missing, variadic, typed(set[int]), typed(object), typed(dict[int, str]), typed(Node), typed("Nowhere")])
def test_unsupported(function):
    """An unsupported parameter is refused at once, and named."""
    with pytest.raises(TypeError, match="value"):
        describe_function(function)


type Endless = list[Endless]


@dataclass
class Hidden:
    """A data class with a parameter that is not a field."""

    a: InitVar[int]


@pytest.mark.parametrize("annotation", [Endless, Hidden, Literal[b"a"], tuple[int, int]])
def test_unusual_types(annotation):
    """Types that cannot be described are refused instead of failing later."""
    with pytest.raises(TypeError, match="value"):
        describe_function(typed(annotation))


def test_docstring_keeps_lists():
    """Paragraphs become one line, while lists keep their lines."""

    def function():
        """Do
        this:

        - one
        - two

        Raises:
            ValueError: never.
        """

    assert describe_function(function).description == "Do this:\n\n- one\n- two"


def test_refused_by_the_data_class():
    """An error of a data class is a wrong value."""

    @dataclass
    class Positive:
        """A checked number."""

        number: int

        def __post_init__(self):
            """Check the number."""
            if self.number < 0:
                raise ValueError("too small")

    with pytest.raises(InvalidValue, match='"value" is refused: too small'):
        describe_function(typed(Positive)).convert({"value": {"number": -1}})
