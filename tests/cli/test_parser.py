"""Tests of the token streams, ported from upstream `packages/cli/tests/parser.spec.ts`."""

import sys

import pytest
from pycordis_cli import Input, Token


def contents(input):
    """Read all tokens of `input`."""
    result = []
    while not input.is_empty():
        result.append(input.next().content)
    return result


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("foo bar  baz", ["foo", "bar", "baz"]),
        ("  foo bar ", ["foo", "bar"]),
        ("", []),
        ("   ", []),
        ('"foo bar" baz', ["foo bar", "baz"]),
        ("'foo bar' baz", ["foo bar", "baz"]),
        ("“foo bar” baz", ["foo bar", "baz"]),
        ("‘foo bar’ baz", ["foo bar", "baz"]),
        ("`foo bar` baz", ["foo bar", "baz"]),
        ('"" x', ["", "x"]),
        ('"open quote', ["open quote"]),
        ('"a"b c" d', ['a"b c', "d"]),
    ],
)
def test_string(text, expected):
    """A string is split at whitespace, except within quotes."""
    assert contents(Input.String(text)) == expected


def test_quotes():
    """A token knows its quotes."""
    input = Input.String('foo "bar"')
    assert input.next() == Token("foo", None)
    assert input.next() == Token("bar", ('"', '"'))


@pytest.mark.parametrize("create", [Input.String, lambda text: Input.Argv(text.split())])
def test_drain_and_unshift(create):
    """Tokens that were pushed back come first, also in the drained text."""
    input = create("a b c d")
    a, b = input.next(), input.next()
    input.unshift(b)
    input.unshift(a)
    assert input.next() == a
    input.unshift(a)
    assert input.drain() == "a b c d"
    assert input.is_empty() and input.drain() == ""


def test_drain_keeps_quotes():
    """The drained text is written as in the input."""
    input = Input.String('"foo bar" baz')
    input.unshift(input.next())
    assert input.drain() == '"foo bar" baz'


def test_argv(monkeypatch):
    """The arguments of the process are used by default, and are not modified."""
    monkeypatch.setattr(sys, "argv", ["program", "foo bar", "baz"])
    assert contents(Input.Argv()) == ["foo bar", "baz"]
    assert sys.argv == ["program", "foo bar", "baz"]
    assert Input.Argv([]).is_empty()
