"""Colors of the output."""

from __future__ import annotations

import sys
import unicodedata  # recognizes wide characters
from typing import Any

from pycordis.utils import supports_color


def style(text: str, code: str, stream: Any = None) -> str:
    """Color a text, unless the output does not support it.

    Args:
        text: text to color.
        code: numbers of the ANSI sequence, such as `1;32` for bold green.
        stream: stream to which the text is written, by default the standard output.
    """
    return f"\x1b[{code}m{text}\x1b[0m" if supports_color(stream or sys.stdout) else text


def pad(text: str, width: int) -> str:
    """Fill a text with spaces, considering that Chinese characters take two columns.

    Args:
        text: text without colors.
        width: number of columns.
    """
    return text + " " * (width - measure(text))


def measure(text: str) -> int:
    """Return the number of columns that a text takes in the terminal.

    Args:
        text: text without colors.
    """
    return sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)
