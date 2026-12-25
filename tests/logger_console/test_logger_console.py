"""Tests of the console exporter, ported from upstream `packages/logger-console/tests/index.spec.ts`."""

import io
import re
import sys

import pytest
from pycordis import Context, ValidationError
from pycordis.utils import supports_color
from pycordis_logger import LoggerService
from pycordis_logger_console import ConsoleExporter


@pytest.fixture
def clock(monkeypatch):
    """Replace the clock with a list holding the current time."""
    now = [1_000_000_000.0]
    monkeypatch.setattr("time.time", lambda: now[0])
    return now


async def create(**config):
    """Create an application that prints with `config`, and return the exporter as well."""
    ctx = Context()
    await ctx.use(LoggerService)
    return ctx, await ctx.use(ConsoleExporter, {"colors": 0, "show_time": "", **config})


async def test_output(clock, capsys):
    """Messages are printed with their level, name and time difference."""
    ctx, exporter = await create(show_diff=True)
    logger = ctx["std:logger"]("test")
    logger.error(ExceptionGroup("outer", [ValueError("message")]))
    clock[0] += 0.002
    logger.info({"foo": "bar"})
    clock[0] += 5
    exporter.formatters["x"] = lambda value, exporter, message: "custom"
    logger.info("%x%%x", 1)
    logger.debug("dropped")
    assert capsys.readouterr().out.splitlines() == [
        "[E] test ValueError: message +0ms",
        "[I] test {'foo': 'bar'} +2ms",
        "[I] test custom%x +5s",
    ]


async def test_label(capsys):
    """Continued lines are aligned with the message."""
    ctx, _ = await create(label={"align": "right", "width": 10, "margin": 2})
    ctx["std:logger"]("test").info("message\nmessage")
    assert capsys.readouterr().out == "      test  [I]  message\n                 message\n"


async def test_time(capsys):
    """The time is that of the message."""
    ctx, _ = await create(show_time="%Y-%m-%d %H:%M:%S ")
    ctx["std:logger"]("test").info("a\nb")
    first, second = capsys.readouterr().out.splitlines()
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d \[I\] test a", first)
    assert second == " " * 24 + "b"


async def test_levels(capsys):
    """The levels of the config select the messages."""
    ctx, _ = await create(levels={"a": 3, "default": 0})
    ctx["std:logger"]("a").debug("shown")
    ctx["std:logger"]("b").warn("hidden")
    assert capsys.readouterr().out == "[D] a shown\n"


async def test_colors(capsys):
    """Colors do not change the alignment."""
    ctx, _ = await create(colors=2, label={"width": 6})
    ctx["std:logger"]("test").info("a")
    text = capsys.readouterr().out
    assert "\x1b[38;5;" in text and re.sub(r"\x1b\[[\d;]*m", "", text) == "[I] test   a\n"


async def test_unload(capsys):
    """Nothing is printed after the component is removed."""
    ctx, exporter = await create()
    await exporter.ctx.fiber.dispose()
    ctx["std:logger"].info("hidden")
    assert capsys.readouterr().out == ""


async def test_text_that_the_console_cannot_encode(monkeypatch):
    """Unsupported characters are escaped instead of being lost."""
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="ascii", newline="\n"))
    ctx, _ = await create()
    ctx["std:logger"]("test").info("中")
    assert raw.getvalue() == b"[I] test \\u4e2d\n"


@pytest.mark.parametrize("config", [{"colors": "red"}, {"unknown": 1}, {"label": {"align": "center"}}, {"levels": 1}])
async def test_invalid_config(config):
    """Mistakes in the config are rejected."""
    with pytest.raises(ValidationError):
        await create(**config)


@pytest.mark.parametrize(
    ("env", "tty", "expected"),
    [
        ({}, False, 0),
        ({"NO_COLOR": "1"}, True, 0),
        ({"TERM": "dumb"}, True, 0),
        ({"FORCE_COLOR": "2"}, False, 2),
        ({"FORCE_COLOR": "0"}, True, 0),
        ({"FORCE_COLOR": ""}, False, 1),
        ({"COLORTERM": "truecolor"}, True, 3),
    ],
)
def test_supports_color(monkeypatch, env, tty, expected):
    """The number of colors follows the environment and the stream."""
    for name in ("NO_COLOR", "FORCE_COLOR", "TERM", "COLORTERM"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    stream = io.StringIO()
    stream.isatty = lambda: tty
    assert supports_color(stream) == expected
