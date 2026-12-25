"""Token streams, ported from upstream `packages/cli/src/parser.ts`."""

from __future__ import annotations

import re  # finds the end of a token
import sys  # arguments of the process
from collections.abc import Sequence
from typing import NamedTuple

# Characters that open a quoted token, and the character that closes each of them.
_QUOTES = dict(zip("\"'“‘`", "\"'”’`", strict=True))


class Token(NamedTuple):
    """A part of the input."""

    # Text without quotes.
    content: str
    # Opening and closing quote, or `None`. The closing one is empty if it is missing.
    quotes: tuple[str, str] | None = None


class Input:
    """A stream of tokens, created as `Input.String(text)` or `Input.Argv(list)`."""

    # Implementations, defined below.
    String: type[StringInput]  # splits a line of text
    Argv: type[ArgvInput]  # reads arguments that are already split

    def __init__(self) -> None:
        """Create a stream without tokens."""
        # Tokens that were pushed back, the next one last.
        self._buffer: list[Token] = []

    def is_empty(self) -> bool:
        """Return whether there are no more tokens."""
        return not self._buffer and not self._has_rest()

    def next(self) -> Token:
        """Remove and return the next token; the stream must not be empty."""
        return self._buffer.pop() if self._buffer else self._read()

    def unshift(self, token: Token) -> None:
        """Push back a token.

        Args:
            token: token to return next.
        """
        self._buffer.append(token)

    def drain(self) -> str:
        """Remove all tokens and return their text."""
        # Text of the tokens that were pushed back, with their quotes.
        parts = [token.content if token.quotes is None else token.content.join(token.quotes) for token in self._buffer[::-1]]
        self._buffer.clear()
        if self._has_rest():
            parts.append(self._drain_rest())
        return " ".join(parts)

    def _has_rest(self) -> bool:
        """Return whether some input has not been read."""
        raise NotImplementedError

    def _read(self) -> Token:
        """Read a token from the rest of the input."""
        raise NotImplementedError

    def _drain_rest(self) -> str:
        """Remove and return the rest of the input."""
        raise NotImplementedError


class StringInput(Input):
    """Splits a string at whitespace, except within quotes."""

    def __init__(self, input: str) -> None:
        """Create a stream.

        Args:
            input: text to split.
        """
        super().__init__()
        self._input = input.lstrip()

    def _has_rest(self) -> bool:
        """Return whether some text has not been read."""
        return bool(self._input)

    def _read(self) -> Token:
        """Read a token, whose closing quote must be followed by whitespace or the end."""
        # Quotes around the token.
        left = self._input[0]
        right = _QUOTES.get(left)
        # End of the token.
        end = re.search(rf"{right}(\s+|$)|$" if right else r"\s+|$", self._input[1:] if right else self._input)
        assert end is not None
        # Text that starts after the opening quote.
        text = self._input[1:] if right else self._input
        self._input = text[end.end() :]
        return Token(text[: end.start()], (left, right if end[0] else "") if right else None)

    def _drain_rest(self) -> str:
        """Remove and return the rest of the text as it is."""
        # Text that has not been read.
        rest, self._input = self._input, ""
        return rest


class ArgvInput(Input):
    """Reads arguments that are already split."""

    def __init__(self, input: Sequence[str] | None = None) -> None:
        """Create a stream.

        Args:
            input: the arguments, by default those of the process.
        """
        super().__init__()
        # Arguments that have not been read yet, the next one last.
        self._input = list(sys.argv[1:] if input is None else input)[::-1]

    def _has_rest(self) -> bool:
        """Return whether some arguments have not been read."""
        return bool(self._input)

    def _read(self) -> Token:
        """Read an argument."""
        return Token(self._input.pop())

    def _drain_rest(self) -> str:
        """Remove the remaining arguments and join them with spaces."""
        # Text of the arguments.
        rest = " ".join(self._input[::-1])
        self._input.clear()
        return rest


Input.String = StringInput
Input.Argv = ArgvInput
