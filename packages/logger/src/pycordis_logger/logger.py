"""The logger, ported from upstream `packages/logger/src/index.ts`."""

from __future__ import annotations

import re  # finds placeholders and line breaks
import time
import traceback  # formats errors
import weakref  # refers to fibers without keeping them alive
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from enum import IntEnum
from typing import Any

from pycordis import Context, Fiber, Service, SuppressedError, symbols, unwrap
from pycordis.utils import CAUGHT, hyphenate, is_pending, spawn


class LoggerLevel(IntEnum):
    """Severity of a message; an exporter receives the messages up to its own level."""

    # Something failed.
    ERROR = 0
    # Something may need attention.
    WARN = 1
    # Something noteworthy happened.
    INFO = 2
    # Details for developers.
    DEBUG = 3


@dataclass(slots=True, frozen=True)
class Message:
    """A structured log record."""

    # Serial number, increasing within a service.
    sn: int
    # Time in seconds since 1970.
    ts: float
    # Name of the logger.
    name: str
    # Method that was called: `error`, `warn`, `info` or `debug`.
    type: str
    # Severity.
    level: int
    # Arguments of the call.
    args: tuple[Any, ...]
    # Weak reference to the fiber that logged the message.
    fiber: weakref.ref[Fiber] | None = None


# Replaces a placeholder: `(value, exporter, message)`.
type Formatter = Callable[[Any, Exporter, Message], Any]


class Exporter:
    """Receiver of messages, created with a function or by overriding `export()`."""

    def __init__(
        self,
        export: Callable[[Message], Any] | None = None,
        *,
        colors: int = 0,
        max_length: int = 10240,
        levels: Mapping[str, int] | None = None,
        formatters: Mapping[str, Formatter] | None = None,
    ) -> None:
        """Create an exporter.

        Args:
            export: receives each message; it may be asynchronous.
            colors: 0 for none, 1 for 16 colors, 2 or more for 256 colors and decorations.
            max_length: length beyond which a line is truncated.
            levels: highest level to receive by logger name, where `default` applies to the other names.
            formatters: placeholder characters with their formatters, which replace the built-in ones.
        """
        if export is not None:
            self.export = export  # type: ignore[method-assign]
        self.colors = colors
        self.max_length = max_length
        self.levels = levels
        self.formatters = formatters

    def export(self, message: Message) -> Any:
        """Receive a message.

        Args:
            message: the message.
        """
        raise NotImplementedError


def _safe_format(value: Any, format: Callable[[], Any], reveal: bool) -> str:
    """Format a value without raising.

    Args:
        value: value to format.
        format: formats the value.
        reveal: whether `str(value)` may be used if this fails. The formatter of
            an exporter may exist to hide the value.
    """
    try:
        return str(format())
    except Exception:
        pass
    if reveal:
        try:
            return str(value)
        except Exception:
            pass
    return "[unformattable]"


def _to_int(value: Any, exporter: Exporter, message: Message) -> int:
    """Format `%d` and `%i`.

    Args:
        value: number or text.
        exporter: receiver of the text.
        message: message being formatted.
    """
    return value if isinstance(value, int) else int(float(value))


# Built-in formatters by placeholder character.
_FORMATTERS: dict[str, Formatter] = {
    "s": lambda value, exporter, message: str(value),
    "d": _to_int,
    "i": _to_int,
    "f": lambda value, exporter, message: float(value),
    "o": lambda value, exporter, message: repr(value),
    "O": lambda value, exporter, message: repr(value),
    "c": lambda value, exporter, message: "",
    "C": lambda value, exporter, message: Logger.color(exporter, Logger.code(message.name, exporter.colors), value),
}

# Colors of logger names on a terminal with 16 colors.
_C16 = (6, 2, 3, 4, 5, 1)
# Colors of logger names on a terminal with 256 colors.
_C256 = (
    20, 21, 26, 27, 32, 33, 38, 39, 40, 41, 42, 43, 44, 45, 56, 57, 62,
    63, 68, 69, 74, 75, 76, 77, 78, 79, 80, 81, 92, 93, 98, 99, 112, 113,
    129, 134, 135, 148, 149, 160, 161, 162, 163, 164, 165, 166, 167, 168,
    169, 170, 171, 172, 173, 178, 179, 184, 185, 196, 197, 198, 199, 200,
    201, 202, 203, 204, 205, 206, 207, 208, 209, 214, 215, 220, 221,
)  # fmt: skip


def _expand_error(value: Any, visited: set[int]) -> Iterator[Any]:
    """Split an error into the errors that it combines, in the order in which they occurred.

    Args:
        value: value being logged, which is usually an error.
        visited: identities of the errors seen so far, which are logged only once.
    """
    if not isinstance(value, BaseException):
        yield value
        return
    if id(value) in visited:
        return
    visited.add(id(value))
    try:
        # Error that led to this one.
        cause = value.__cause__ or (None if value.__suppress_context__ else value.__context__)
    except Exception:
        cause = None
    if cause is not None:
        yield from _expand_error(cause, visited)
    if isinstance(value, BaseExceptionGroup):
        # Errors combined by this one, in order.
        members = value.exceptions
    elif isinstance(value, SuppressedError):
        members = (value.suppressed, value.error)
    else:
        yield value
        return
    for member in members:
        yield from _expand_error(member, visited)


@dataclass(slots=True)
class _Delivery:
    """History of an exporter, which prevents repeated reports of its failures."""

    # Serial number of the latest message that was delivered.
    success: int = 0
    # Serial number of the latest message whose failure was reported.
    reported: int | None = None


class Logger:
    """Sends messages under a fixed name, see `LoggerService`."""

    def __init__(
        self, service: LoggerService, name: str, level: int | None = None, fiber: weakref.ref[Fiber] | None = None
    ) -> None:
        """Create a logger; use `ctx["std:logger"](name)` instead.

        Args:
            service: service that owns the exporters.
            name: name shown with each message.
            level: highest level sent to the exporters that do not specify one, `INFO` by default.
            fiber: weak reference to the fiber that owns the logger.
        """
        self._service = service
        self.name = name
        self.level = level
        self.fiber = fiber

    # ----------------------------------------------------------------------
    # Formatting
    # ----------------------------------------------------------------------

    @staticmethod
    def color(exporter: Exporter, code: int, value: Any, decoration: str = "") -> str:
        """Color a value, unless the exporter does not support it.

        Args:
            exporter: receiver of the text.
            code: number of the color.
            value: value to color.
            decoration: further codes such as `;1` for bold, which require 256 colors.
        """
        if not exporter.colors:
            return str(value)
        return f"\x1b[3{code if code < 8 else f'8;5;{code}'}{decoration if exporter.colors >= 2 else ''}m{value}\x1b[0m"

    @staticmethod
    def code(name: str, level: int = 0) -> int:
        """Return the color of a logger name, which is always the same.

        Args:
            name: name of the logger.
            level: color support of the exporter.
        """
        if not level:
            return 0
        # 32-bit signed hash, like in JavaScript.
        hash = 0
        for char in name:
            hash = (hash * 7 + ord(char) + 13 + 2**31) % 2**32 - 2**31
        # Available colors.
        colors = _C256 if level >= 2 else _C16
        return colors[abs(hash) % len(colors)]

    @staticmethod
    def format(exporter: Exporter, message: Message) -> str:
        """Format a message into text.

        If the first argument is a string, its placeholders are replaced with
        the following arguments: `%s` for text, `%d` or `%i` for an integer,
        `%f` for a number, `%o` for `repr()`, `%C` for text in the color of the
        logger, `%c` for nothing, and `%%` for a percent sign. The remaining
        arguments are appended.

        Args:
            exporter: receiver of the text.
            message: message to format.
        """
        # Arguments that have not been used yet.
        args = deque(message.args)
        # Template with placeholders.
        template = "%o"
        if args and isinstance(args[0], BaseException):
            # The cause is logged as a message of its own.
            template, args[0] = "%s", "".join(traceback.format_exception(args[0], chain=False)).rstrip("\n")
        elif args and isinstance(args[0], str):
            template = args.popleft()
        # Formatters of the exporter.
        custom = exporter.formatters or {}

        def replace(match: re.Match[str]) -> str:
            """Replace one placeholder.

            Args:
                match: the placeholder.
            """
            # Character after the percent sign.
            char = match[1]
            if char == "%":
                return "%"
            # Formatter of the character.
            formatter = custom.get(char) or _FORMATTERS.get(char)
            if formatter is None or not args:
                return match[0]
            # Argument that belongs to the placeholder.
            value = args.popleft()
            return _safe_format(value, lambda: formatter(value, exporter, message), char not in custom)

        # Parts of the text, separated by spaces.
        parts = [re.sub(r"%([a-zA-Z%])", replace, template)]
        for arg in args:
            if arg is None or isinstance(arg, (str, int, float)):
                parts.append(str(arg))
            else:
                # Formatter of objects.
                formatter = custom.get("o") or _FORMATTERS["o"]
                parts.append(_safe_format(arg, lambda arg=arg, f=formatter: f(arg, exporter, message), "o" not in custom))
        # Length beyond which a line is truncated.
        limit = exporter.max_length
        return "\n".join(
            line[:limit] + "..." if len(line) > limit else line for line in re.split(r"\r?\n", " ".join(parts))
        )

    # ----------------------------------------------------------------------
    # Sending
    # ----------------------------------------------------------------------

    def error(self, *args: Any) -> None:
        """Log a failure.

        Args:
            args: a single value or error, or a template with its arguments, see `format()`.
        """
        self._log("error", LoggerLevel.ERROR, args)

    def warn(self, *args: Any) -> None:
        """Log something that may need attention.

        Args:
            args: a single value or error, or a template with its arguments, see `format()`.
        """
        self._log("warn", LoggerLevel.WARN, args)

    def info(self, *args: Any) -> None:
        """Log something noteworthy.

        Args:
            args: a single value or error, or a template with its arguments, see `format()`.
        """
        self._log("info", LoggerLevel.INFO, args)

    def debug(self, *args: Any) -> None:
        """Log details for developers.

        Args:
            args: a single value or error, or a template with its arguments, see `format()`.
        """
        self._log("debug", LoggerLevel.DEBUG, args)

    def _log(self, type: str, level: int, args: tuple[Any, ...]) -> None:
        """Send a message, or one for each error combined by a single argument.

        Args:
            type: name of the method.
            level: severity.
            args: arguments of the method.
        """
        if len(args) == 1:
            for value in _expand_error(args[0], set()):
                self._dispatch(type, level, (value,))
        else:
            self._dispatch(type, level, args)

    def _dispatch(self, type: str, level: int, args: tuple[Any, ...], report: bool = False) -> None:
        """Send a message to every exporter.

        The failure of an exporter does not affect the others. It is reported as
        a message after this one, unless the message is itself such a report.

        Args:
            type: name of the method.
            level: severity.
            args: arguments of the message.
            report: whether the message reports the failure of an exporter.
        """
        # Service that owns the exporters.
        service = self._service
        service._sn += 1
        # The message.
        message = Message(service._sn, time.time(), self.name, type, level, args, self.fiber)

        def resolve(exporter: Exporter) -> None:
            """Remember a delivery.

            Args:
                exporter: exporter that received the message.
            """
            if not report:
                # History of the exporter.
                delivery = service._deliveries.setdefault(exporter, _Delivery())
                delivery.success = max(delivery.success, message.sn)

        def reject(exporter: Exporter) -> bool:
            """Remember a failure, and return whether to report it.

            Consecutive failures are reported once. They are ordered by message,
            and not by the time at which an asynchronous exporter settles.

            Args:
                exporter: exporter that failed.
            """
            if report:
                return False
            # History of the exporter.
            delivery = service._deliveries.setdefault(exporter, _Delivery())
            if delivery.reported is not None and not delivery.reported < delivery.success < message.sn:
                return False
            delivery.reported = message.sn
            return True

        async def wait(exporter: Exporter, result: Any) -> None:
            """Wait for an asynchronous exporter.

            Args:
                exporter: exporter that is receiving the message.
                result: awaitable returned by the exporter.
            """
            try:
                await result
            except CAUGHT as error:
                if reject(exporter):
                    self._report(error)
            else:
                resolve(exporter)

        # Failures to report.
        errors: list[BaseException] = []
        for exporter in list(service._exporters.values()):
            try:
                # Levels requested by the exporter.
                levels = exporter.levels or {}
                # Highest level to send.
                limit = levels.get(self.name, levels.get("default", self.level))
                if level > (LoggerLevel.INFO if limit is None else limit):
                    continue
                # Awaitable of an asynchronous exporter.
                result = exporter.export(message)
                if is_pending(result):
                    spawn(wait(exporter, result))
                else:
                    resolve(exporter)
            except Exception as error:
                if reject(exporter):
                    errors.append(error)
        for error in errors:
            self._report(error)

    def _report(self, error: BaseException) -> None:
        """Log the failure of an exporter.

        Args:
            error: error raised by the exporter.
        """
        # Logger of the service itself.
        logger = self._service("logger")
        for value in _expand_error(error, set()):
            logger._dispatch("error", LoggerLevel.ERROR, (value,), report=True)


class LoggerService(Service):
    """The service `std:logger`.

    Calling it creates a named `Logger`. Its own methods `error()`, `warn()`,
    `info()` and `debug()` use the name of the calling component. The
    interception metadata `name` and `level` replaces the defaults.

    Errors that components cannot raise to a caller are logged as well.
    """

    # Number of messages kept in `buffer`.
    buffer_size = 1000

    def __init__(self, ctx: Context) -> None:
        """Provide the service.

        Args:
            ctx: context of the component.
        """
        super().__init__(ctx, "std:logger")
        # Latest messages.
        self.buffer: deque[Message] = deque(maxlen=self.buffer_size)
        # Serial number of the latest message, and of the latest exporter.
        self._sn = self._exporter_sn = 0
        # Registered exporters, in order.
        self._exporters: dict[int, Exporter] = {}
        # History of each exporter.
        self._deliveries: weakref.WeakKeyDictionary[Exporter, _Delivery] = weakref.WeakKeyDictionary()
        self.exporter(Exporter(self.buffer.append, colors=3))
        ctx[Context.components].on("error", self._on_error)

    def _on_error(self, fiber: Fiber, error: BaseException) -> None:
        """Log an error that has no caller.

        Args:
            fiber: fiber in which the error occurred.
            error: the error.
        """
        if not self.__cordis_filter__(fiber.ctx):
            return
        # The service as seen by the fiber, which is unavailable while the service itself loads or unloads.
        service = fiber.ctx.get("std:logger")
        (self if service is None else service).error(error)

    def exporter(self, exporter: Exporter) -> Callable[[], Any]:
        """Register an exporter until the calling component unloads.

        Args:
            exporter: receiver of the messages.

        Returns:
            a disposer that removes the exporter.
        """

        def setup() -> Callable[[], Any]:
            """Add the exporter and return the inverse."""
            self._exporter_sn += 1
            # Identifier of the registration.
            id = self._exporter_sn
            # Registered exporters.
            exporters = self._exporters
            exporters[id] = exporter
            return lambda: exporters.pop(id) and None

        return self.ctx.effect(setup, "logger.exporter()")

    def __call__(self, name: str | None = None) -> Logger:
        """Create a logger.

        Args:
            name: name shown with each message, by default that of the calling component.
        """
        # Fiber of the calling code.
        fiber = (getattr(self, symbols.caller, None) or self.ctx).fiber
        # Interception metadata of the caller.
        config = self.__cordis_resolve_intercept__()
        if name is None:
            name = config.get("name") or hyphenate(fiber.name)
        return Logger(unwrap(self), name, config.get("level"), weakref.ref(fiber))

    def error(self, *args: Any) -> None:
        """Log a failure under the name of the calling component.

        Args:
            args: arguments of `Logger.error()`.
        """
        self().error(*args)

    def warn(self, *args: Any) -> None:
        """Log something that may need attention under the name of the calling component.

        Args:
            args: arguments of `Logger.warn()`.
        """
        self().warn(*args)

    def info(self, *args: Any) -> None:
        """Log something noteworthy under the name of the calling component.

        Args:
            args: arguments of `Logger.info()`.
        """
        self().info(*args)

    def debug(self, *args: Any) -> None:
        """Log details for developers under the name of the calling component.

        Args:
            args: arguments of `Logger.debug()`.
        """
        self().debug(*args)
