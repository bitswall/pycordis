"""Tests of the logger, ported from upstream `packages/logger/tests/index.spec.ts`."""

import asyncio
import logging

import pytest
from pycordis import Context, Service, SuppressedError
from pycordis_logger import Exporter, Logger, LoggerLevel, LoggerService, LoggingHandler, Message


async def sleep():
    """Let every callback that is ready run."""
    for _ in range(20):
        await asyncio.sleep(0)


def capture(ctx):
    """Collect every message sent to the logger of `ctx`."""
    messages = []
    ctx["std:logger"].exporter(Exporter(messages.append, levels={"default": LoggerLevel.DEBUG}))
    return messages


async def setup():
    """Create an application with a logger, and collect its messages."""
    ctx = Context()
    await ctx.use(LoggerService)
    return ctx, capture(ctx)


class Foo(Service):
    """A service that logs from its method."""

    name = "foo:driver"

    def __init__(self, ctx):
        """Provide `ctx.foo`."""
        super().__init__(ctx, "foo")

    def action(self):
        """Log a message."""
        self.ctx.get("std:logger").debug("from action")


async def test_buffer_is_bounded():
    """Only the latest messages are kept, in order."""
    ctx, _ = await setup()
    for index in range(1005):
        ctx["std:logger"].info(index)
    buffer = ctx["std:logger"].buffer
    assert [message.args[0] for message in buffer] == list(range(5, 1005))


async def test_exporter_is_an_effect_of_the_caller():
    """The exporter is removed by its disposer, or with the component that registered it."""
    ctx, _ = await setup()
    first, second = [], []
    dispose = ctx["std:logger"].exporter(Exporter(first.append))

    def component(ctx):
        """Register an exporter."""
        ctx["std:logger"].exporter(Exporter(second.append))

    fiber = ctx.inject(["std:logger"], component)
    await fiber
    ctx["std:logger"].info("one")
    dispose()
    ctx["std:logger"].info("two")
    await fiber.dispose()
    ctx["std:logger"].info("three")
    assert [message.args[0] for message in first] == ["one"]
    assert [message.args[0] for message in second] == ["one", "two"]


async def test_message_fields():
    """A message describes when, where and how it was logged."""
    ctx, captured = await setup()
    ctx["std:logger"].warn("a %s", "b")
    message = captured[0]
    assert (message.type, message.level, message.args) == ("warn", LoggerLevel.WARN, ("a %s", "b"))
    assert message.sn == 1 and message.ts > 1.6e9 and message.fiber() is ctx.fiber


async def test_name_of_the_caller():
    """A logger is named after the calling fiber."""
    ctx, captured = await setup()

    def fooBar(ctx):  # noqa: N802 - the name to hyphenate
        """Log a message."""
        ctx["std:logger"].info("hello")

    await ctx.inject(["std:logger"], fooBar)
    ctx["std:logger"].info("hello")
    ctx["std:logger"]("custom").info("hello")
    ctx.intercept("std:logger", {"name": "intercepted"})["std:logger"].info("hello")
    assert [message.name for message in captured] == ["foo-bar", "root", "custom", "intercepted"]


async def test_name_within_a_service():
    """A service method logs with the name of the service, unless its caller overrides it."""
    ctx, captured = await setup()
    await ctx.use(Foo)
    ctx.foo.action()
    ctx.intercept("std:logger", {"name": "caller"}).foo.action()
    assert [message.name for message in captured] == ["foo:driver", "caller"]


async def test_name_within_nested_services():
    """The innermost service gives the name, and the outer one is restored."""
    ctx, captured = await setup()

    class Bar(Service):
        """A service that calls another one."""

        name = "bar:driver"
        inject = ["foo"]

        def __init__(self, ctx):
            """Provide `ctx.bar`."""
            super().__init__(ctx, "bar")

        def action(self):
            """Call the other service, then log."""
            self.ctx.foo.action()
            self.ctx.get("std:logger").debug("from bar")

    await ctx.use(Foo)
    await ctx.use(Bar)
    await ctx.inject(["bar"], lambda ctx: ctx.bar.action())
    assert [message.name for message in captured] == ["foo:driver", "bar:driver"]


async def test_level():
    """A message is dropped if its level exceeds that of the exporter, the caller, or `INFO`."""
    ctx, _ = await setup()
    plain, levels = [], []
    ctx["std:logger"].exporter(Exporter(plain.append))
    ctx["std:logger"].exporter(Exporter(levels.append, levels={"a": 0, "default": 1}))
    for name in "ab":
        logger = ctx["std:logger"](name)
        logger.info("info")
        logger.warn("warn")
        logger.error("error")
    ctx.intercept("std:logger", {"level": LoggerLevel.DEBUG})["std:logger"]("a").debug("debug")
    ctx["std:logger"].debug("dropped")
    assert [message.type for message in plain] == ["info", "warn", "error"] * 2 + ["debug"]
    assert [(message.name, message.type) for message in levels] == [("a", "error"), ("b", "warn"), ("b", "error")]


async def test_reported_errors_are_logged_in_their_realm():
    """An error that has no caller is logged by the logger of the realm."""
    ctx, captured = await setup()
    isolated = ctx.isolate("std:logger")
    await isolated.use(LoggerService)
    others = capture(isolated)
    error = ValueError("cleanup")

    def fooBar(ctx):  # noqa: N802
        """Fail on unload."""

        def dispose():
            """Raise."""
            raise error

        ctx.effect(lambda: dispose)

    fiber = ctx.use(fooBar)
    await fiber
    await fiber.dispose()
    messages = [message for message in captured if message.type == "error"]
    assert [(message.name, message.args) for message in messages] == [("foo-bar", (error,))]
    assert messages[0].fiber() is fiber
    assert not others


def values(captured):
    """Return the first argument of each message."""
    return [message.args[0] for message in captured]


async def test_exception_group_is_flattened():
    """The members of a group are logged separately."""
    ctx, captured = await setup()
    a, b, c = ValueError("a"), ValueError("b"), ValueError("c")
    ctx["std:logger"].warn(ExceptionGroup("outer", [a, ExceptionGroup("inner", [b, c])]))
    assert values(captured) == [a, b, c]


async def test_unrelated_attributes_are_ignored():
    """An ordinary error with similar attributes is logged as it is."""
    ctx, captured = await setup()
    error = ValueError("plain")
    error.exceptions, error.error, error.suppressed = [ValueError("a")], ValueError("b"), ValueError("c")
    ctx["std:logger"].warn(error)
    assert values(captured) == [error]


async def test_suppressed_errors_are_logged_in_order_of_occurrence():
    """The earliest error comes first."""
    ctx, captured = await setup()
    a, b, c = ValueError("a"), ValueError("b"), ValueError("c")
    ctx["std:logger"].warn(SuppressedError(c, SuppressedError(b, a)))
    assert values(captured) == [a, b, c]


async def test_cyclic_errors_are_logged_once():
    """A cycle terminates."""
    ctx, captured = await setup()
    a, b = ValueError("a"), ValueError("b")
    suppressed = SuppressedError(a, b)
    suppressed.suppressed = suppressed
    ctx["std:logger"].warn(suppressed)
    assert values(captured) == [a]
    captured.clear()
    a.__cause__, b.__cause__ = b, a
    ctx["std:logger"].warn(a)
    assert values(captured) == [b, a]


async def test_causes_are_logged_first():
    """Explicit and implicit causes are logged before the error, unless suppressed."""
    ctx, captured = await setup()
    cause = ValueError("cause")
    explicit, implicit, hidden = ValueError("explicit"), ValueError("implicit"), ValueError("hidden")
    explicit.__cause__ = cause
    implicit.__context__ = explicit
    hidden.__context__ = cause
    hidden.__suppress_context__ = True
    ctx["std:logger"].warn(ExceptionGroup("group", [implicit, explicit]))
    ctx["std:logger"].warn(hidden)
    assert values(captured) == [cause, explicit, implicit, hidden]


async def test_error_that_cannot_be_inspected():
    """The other errors are still expanded."""
    ctx, captured = await setup()

    class Broken(Exception):
        """An error whose cause cannot be read."""

        @property
        def __cause__(self):
            """Raise instead of returning the cause."""
            raise ValueError("broken cause")

    broken, outer, sibling = Broken(), ValueError("outer"), ValueError("sibling")
    outer.__cause__ = broken
    ctx["std:logger"].warn(ExceptionGroup("group", [outer, sibling]))
    assert values(captured) == [broken, outer, sibling]


# --------------------------------------------------------------------------
# Failures of exporters
# --------------------------------------------------------------------------


def reports(captured):
    """Return the text of the reported failures."""
    return [str(message.args[0]) for message in captured if message.name == "logger"]


async def test_failure_is_reported_to_every_exporter():
    """The report follows the message, and reaches the failing exporter too."""
    ctx = Context()
    await ctx.use(LoggerService)
    received = []

    def export(message):
        """Fail for one message."""
        if message.args[0] == "bad":
            raise ValueError("cannot export bad")
        received.append(message)

    ctx["std:logger"].exporter(Exporter(export))
    captured = capture(ctx)
    ctx["std:logger"].info("bad")
    assert [(m.name, m.type, str(m.args[0])) for m in captured] == [
        ("root", "info", "bad"), ("logger", "error", "cannot export bad"),
    ]  # fmt: skip
    assert values(received) == [captured[1].args[0]]


async def test_persistent_failure_is_reported_once():
    """A failure is reported again only after a successful delivery."""
    ctx, captured = await setup()
    broken = True

    def export(message):
        """Fail for ordinary messages."""
        if broken and message.name != "logger":
            raise ValueError("broken")

    ctx["std:logger"].exporter(Exporter(export))
    ctx["std:logger"].info("one")
    ctx["std:logger"].info("two")
    assert len(reports(captured)) == 1
    broken = False
    ctx["std:logger"].info("three")
    broken = True
    ctx["std:logger"].info("four")
    assert len(reports(captured)) == 2


async def test_permanently_failing_exporter_does_not_recurse():
    """A report that fails is dropped."""
    ctx, captured = await setup()

    def export(message):
        """Always fail."""
        raise ValueError("broken")

    ctx["std:logger"].exporter(Exporter(export))
    ctx["std:logger"].info("one")
    assert reports(captured) == ["broken"]


async def test_asynchronous_failures_are_ordered_by_message():
    """The order of settlement does not matter."""
    ctx, captured = await setup()
    pending = {}

    def export(message):
        """Return a future, except for one message."""
        if message.args[0] == "s" or message.name == "logger":
            return None
        pending[message.args[0]] = asyncio.get_running_loop().create_future()
        return pending[message.args[0]]

    ctx["std:logger"].exporter(Exporter(export))
    # two runs of failures, separated by a delivery
    for label in "absc":
        ctx["std:logger"].info(label)
    ctx["std:logger"].info("d")
    for label in "acbd":
        pending[label].set_exception(ValueError(label))
    await sleep()
    assert sorted(reports(captured)) == ["a", "c"]


async def test_asynchronous_exporter():
    """A coroutine function may export messages."""
    ctx, captured = await setup()

    async def export(message):
        """Fail after a while."""
        await asyncio.sleep(0)
        raise ValueError(f"cannot export {message.args[0]}")

    ctx["std:logger"].exporter(Exporter(export))
    ctx["std:logger"].info("one")
    ctx["std:logger"].info("two")
    await sleep()
    assert reports(captured) == ["cannot export one"]


async def test_exporter_whose_levels_cannot_be_read():
    """The other exporters still receive the message."""
    ctx = Context()
    await ctx.use(LoggerService)

    class Broken(Exporter):
        """An exporter without readable levels."""

        @property
        def levels(self):
            """Raise."""
            raise ValueError("broken levels")

        @levels.setter
        def levels(self, value):
            """Ignore the default."""

    ctx["std:logger"].exporter(Broken())
    captured = capture(ctx)
    ctx["std:logger"].info("message")
    assert [str(message.args[0]) for message in captured] == ["message", "broken levels"]


# --------------------------------------------------------------------------
# Formatting
# --------------------------------------------------------------------------


def render(*args, name="test", **options):
    """Format a message for an exporter with `options`."""
    message = Message(sn=1, ts=0.0, name=name, type="info", level=LoggerLevel.INFO, args=args)
    return Logger.format(Exporter(**options), message)


class Unprintable:
    """An object that cannot be formatted."""

    def __repr__(self):
        """Raise."""
        raise ValueError("broken")


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("a %s b", 1), "a 1 b"),
        (("%d %i %f", 1.9, "2", "1.5"), "1 2 1.5"),
        (("%o", {"a": [1]}), "{'a': [1]}"),
        (("%c%C", "hidden", "shown"), "shown"),
        (("100%% %x", 1), "100% %x 1"),
        (("text", 1, "b", {"c": "d"}, None), "text 1 b {'c': 'd'} None"),
        (({"a": 1}, "b"), "{'a': 1} b"),
        (("%s",), "%s"),
        (("%d", "x"), "x"),
        (("a\r\nb",), "a\nb"),
        ((Unprintable(),), "[unformattable]"),
        (("value", Unprintable(), 1), "value [unformattable] 1"),
    ],
)
def test_format(args, expected):
    """Placeholders are replaced, and the remaining arguments are appended."""
    assert render(*args) == expected


def test_format_error():
    """An error is formatted with its traceback, but without its cause, which is logged separately."""
    try:
        try:
            raise KeyError("cause")
        except KeyError as cause:
            raise ValueError("100%s") from cause
    except ValueError as error:
        text = render(error)
    assert text.startswith("Traceback") and text.endswith("ValueError: 100%s") and "KeyError" not in text


def test_format_truncates_each_line():
    """Each line has a maximum length."""
    assert render("abcdef\nabc", max_length=3) == "abc...\nabc"


def test_format_does_not_reveal_a_value_whose_custom_formatter_fails():
    """A custom formatter may exist to hide the value."""

    def broken(value, exporter, message):
        """Raise."""
        raise ValueError("broken")

    formatters = {"x": broken, "o": broken}
    assert render("secret=%x", "value", formatters=formatters) == "secret=[unformattable]"
    assert render("secret", {"value": 1}, formatters=formatters) == "secret [unformattable]"


def test_color():
    """Names have a stable color that depends on the number of colors."""
    assert Logger.color(Exporter(), 1, "x") == "x"
    assert Logger.color(Exporter(colors=1), 1, "x", ";1") == "\x1b[31mx\x1b[0m"
    assert Logger.color(Exporter(colors=2), 20, "x", ";1") == "\x1b[38;5;20;1mx\x1b[0m"
    # the hash computed by the upstream implementation selects these colors
    assert [Logger.code("test", level) for level in range(4)] == [0, 3, 40, 40]
    assert [Logger.code("a-much-longer-logger-name", level) for level in range(4)] == [0, 2, 209, 209]


# --------------------------------------------------------------------------
# The `logging` module
# --------------------------------------------------------------------------


@pytest.fixture
def stdlib():
    """Return a logger of the `logging` module that is used by no one else."""
    logger = logging.getLogger("tests.bridge")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    yield logger
    logger.handlers.clear()


async def test_logging_handler(stdlib):
    """Records become messages, including their exceptions."""
    ctx, captured = await setup()
    stdlib.addHandler(LoggingHandler(ctx["std:logger"]))
    error = ValueError("error")
    stdlib.debug("a")
    stdlib.info("100%")
    stdlib.warning("b %s", 1)
    stdlib.error("c", exc_info=error)
    assert [(m.name, m.type, Logger.format(Exporter(), m)) for m in captured] == [
        ("tests.bridge", "debug", "a"),
        ("tests.bridge", "info", "100%"),
        ("tests.bridge", "warn", "b 1"),
        ("tests.bridge", "error", "c"),
        ("tests.bridge", "error", "ValueError: error"),
    ]


async def test_logging_handler_in_another_thread(stdlib):
    """A record of another thread is passed to the event loop of the application."""
    ctx, captured = await setup()
    stdlib.addHandler(LoggingHandler(ctx["std:logger"]))
    await asyncio.to_thread(stdlib.warning, "from a thread")
    await sleep()
    assert [message.args[-1] for message in captured] == ["from a thread"]


async def test_logging_handler_ignores_its_own_records(stdlib):
    """An exporter that uses the `logging` module does not recurse."""
    ctx, captured = await setup()
    stdlib.addHandler(LoggingHandler(ctx["std:logger"]))
    ctx["std:logger"].exporter(Exporter(lambda message: stdlib.warning("exported")))
    stdlib.warning("one")
    assert [message.args[-1] for message in captured] == ["one"]
