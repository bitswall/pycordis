"""Console output, ported from upstream `packages/logger-console/src/shared.ts` and `index.ts`."""

from __future__ import annotations

import sys  # standard output
import time
from typing import Any

from pycordis import Context, Result
from pycordis.utils import supports_color
from pycordis_logger import Exporter, Formatter, Logger, Message


def _is_level(value: Any) -> bool:
    """Return whether `value` is a number without fraction.

    Args:
        value: any value.
    """
    return isinstance(value, int) and not isinstance(value, bool)


class ConsoleSchema:
    """Validator of the options of `ConsoleExporter`."""

    # Description and type of each option.
    fields = {
        "colors": ("false or a number from 0 to 3", lambda value: value is False or (_is_level(value) and 0 <= value <= 3)),
        "max_length": ("a positive integer", lambda value: _is_level(value) and value > 0),
        "levels": (
            "a map from names to integers",
            lambda value: isinstance(value, dict) and all(isinstance(k, str) and _is_level(v) for k, v in value.items()),
        ),
        "show_diff": ("a boolean", lambda value: isinstance(value, bool)),
        "show_time": ("a string", lambda value: isinstance(value, str)),
        "label": ("a map with width, margin and align", lambda value: ConsoleSchema.is_label(value)),
    }

    @staticmethod
    def is_label(value: Any) -> bool:
        """Return whether `value` is a valid layout of the logger names.

        Args:
            value: raw option.
        """
        return (
            isinstance(value, dict)
            and value.keys() <= {"width", "margin", "align"}
            and all(_is_level(value.get(key, 0)) and value.get(key, 0) >= 0 for key in ("width", "margin"))
            and value.get("align", "left") in ("left", "right")
        )

    @staticmethod
    def validate(value: Any) -> Result:
        """Validate the options.

        Args:
            value: raw options, all of which may be omitted.
        """
        if value is None:
            return Result({})
        if not isinstance(value, dict):
            return Result(issues=[{"message": "expect a map of options", "path": ()}])
        # Options that are given.
        options = {key: item for key, item in value.items() if item is not None}
        # Problems found so far.
        issues = []
        for key, item in options.items():
            if key not in ConsoleSchema.fields:
                issues.append({"message": f'unknown key "{key}"', "path": (key,)})
                continue
            # Description and check of the option.
            expected, valid = ConsoleSchema.fields[key]
            if not valid(item):
                issues.append({"message": f"{key} must be {expected}", "path": (key,)})
        return Result(issues=issues) if issues else Result(options)


def _format_duration(seconds: float) -> str:
    """Format a duration with its largest unit.

    Args:
        seconds: the duration.
    """
    for unit, size, smaller in (("d", 86400, 3600), ("h", 3600, 60), ("m", 60, 1), ("s", 1, 0.001)):
        # A value that rounds up to a unit is shown in that unit.
        if abs(seconds) >= size - smaller / 2:
            return f"{round(seconds / size)}{unit}"
    return f"{round(seconds * 1000)}ms"


class ConsoleExporter(Exporter):
    """Prints messages to the standard output.

    Its options are:

    - `colors`: 0 for none, 1 for 16 colors, 2 or 3 for 256 colors; detected by default;
    - `max_length`: length beyond which a line is truncated, 10240 by default;
    - `levels`: highest level to print by logger name, where `default` applies to the other names;
    - `show_diff`: whether to append the time since the previous message;
    - `show_time`: format of the time as for `time.strftime()`, or an empty string to omit it;
    - `label`: layout of the logger names: `width`, `margin`, and `align`, which is `left` or `right`.
    """

    # Name of the component.
    name = "logger-console"
    # Services required by the component.
    inject = ["std:logger"]
    # Validator of the options.
    Config = ConsoleSchema

    def __init__(self, ctx: Context, config: dict[str, Any] | None = None) -> None:
        """Start printing.

        Args:
            ctx: context of the component.
            config: options, see the class.
        """
        # Options without the missing ones.
        options = config or {}
        # Colors chosen by the user.
        colors = options.get("colors")
        super().__init__(
            colors=supports_color(sys.stdout) if colors is None else int(colors),
            max_length=options.get("max_length", 10240),
            levels=options.get("levels"),
        )
        self.ctx = ctx
        # Formatters of placeholders, which may be extended.
        self.formatters: dict[str, Formatter] = {}
        # Format of the time, and whether to show the time difference.
        self.show_time: str = options.get("show_time", "%Y-%m-%d %H:%M:%S ")
        self.show_diff: bool = options.get("show_diff", False)
        # Layout of the logger names.
        self.label: dict[str, Any] = options.get("label", {})
        # Time of the previous message.
        self._timestamp = time.time()
        ctx["std:logger"].exporter(self)

    def export(self, message: Message) -> None:
        """Print a message.

        Args:
            message: the message.
        """
        # Text to print.
        text = self.render(message)
        # Current standard output, which is missing in a program without console.
        stream = sys.stdout
        if stream is None:
            return
        try:
            print(text, file=stream, flush=True)
        except UnicodeEncodeError:
            # Encoding that lacks a character of the text.
            encoding = stream.encoding
            print(text.encode(encoding, "backslashreplace").decode(encoding), file=stream, flush=True)

    def render(self, message: Message) -> str:
        """Format a message, including its time, level and name.

        Args:
            message: the message.
        """
        # First letter of the level.
        prefix = f"[{message.type[0].upper()}]"
        # Text between the columns.
        space = " " * self.label.get("margin", 1)
        # Time of the message.
        now = time.strftime(self.show_time, time.localtime(message.ts)) if self.show_time else ""
        # Color of the logger name.
        code = Logger.code(message.name, self.colors)
        # Name with its color, which does not count for the alignment.
        label = Logger.color(self, code, message.name, ";1")
        # Spaces that fill the column of the name.
        padding = " " * max(0, self.label.get("width", 0) - len(message.name))
        # Width of the columns before the text, by which continued lines are indented.
        indent = len(now) + len(prefix) + len(space)
        if self.label.get("align") == "right":
            # Columns before the text.
            head = padding + label + space + prefix + space
            indent += len(padding) + len(message.name) + len(space)
        else:
            head = prefix + space + label + padding + space
        # Complete text.
        output = Logger.color(self, 8, now) if now else ""
        output += head + Logger.format(self, message).replace("\n", "\n" + " " * indent)
        if self.show_diff:
            output += Logger.color(self, code, f" +{_format_duration(message.ts - self._timestamp)}")
        self._timestamp = message.ts
        return output
