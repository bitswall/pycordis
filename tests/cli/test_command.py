"""Tests of commands, ported from upstream `packages/cli/tests/command.spec.ts`."""

import asyncio
import datetime
import re

import pytest
from pycordis import Component, Context, Symbol
from pycordis_cli import Cli, CliSyntaxError, Input, Type

# Key under which a config loader is available to its components.
HOST_KEY = Symbol.for_("cordis.spec.host")


def parse(command, text):
    """Parse `text` with `command`, and return its arguments and options."""
    argv = command.parse(Input.String(text))
    return argv.args, argv.options


# --------------------------------------------------------------------------
# Types
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("type", "text", "expected"),
    [
        ("string", "a", "a"),
        ("number", "1.5", 1.5),
        ("number", "-3", -3),
        ("integer", "-3", -3),
        ("posint", "3", 3),
        ("natural", "0", 0),
        ("date", "2024-01-02", datetime.datetime(2024, 1, 2)),
        ("date", "2024-01-02T03:04", datetime.datetime(2024, 1, 2, 3, 4)),
    ],
)
async def test_builtin_types(app, type, text, expected):
    """An argument is converted to its type."""
    _, cli = await app()
    (value,), _ = parse(cli.command(f"test <value:{type}>"), text)
    assert value == expected
    # a whole number stays an integer
    assert value.__class__ is expected.__class__


@pytest.mark.parametrize(
    ("type", "text"),
    [("number", "x"), ("number", "nan"), ("number", "inf"), ("integer", "1.5"), ("posint", "0"), ("natural", "-1"), ("date", "x")],
)
async def test_invalid_values(app, type, text):
    """An invalid value is a mistake of the user, and names the argument."""
    _, cli = await app()
    with pytest.raises(CliSyntaxError, match=f'invalid value "{text}" for "value": expected'):
        parse(cli.command(f"test <value:{type}>"), text)


async def test_time_of_today(app):
    """A time without date refers to today."""
    _, cli = await app()
    (value,), _ = parse(cli.command("test <value:date>"), "12:30")
    assert value == datetime.datetime.combine(datetime.date.today(), datetime.time(12, 30))


async def test_custom_types(app):
    """A type may be defined by name, and is removed by its disposer."""
    _, cli = await app()
    dispose = cli.define("upper", str.upper)
    assert parse(cli.command("a <value:upper>"), "x")[0] == ["X"]
    dispose()
    with pytest.raises(ValueError, match='unknown type "upper"'):
        cli.command("b <value:upper>")


@pytest.mark.parametrize(
    ("type", "valid", "invalid"),
    [
        (re.compile(r"^\d+$"), "12", "a1"),
        (["a", "b"], "a", "c"),
        (int, "1", "x"),
        (Type(int), "1", "x"),
    ],
)
async def test_types_of_options(app, type, valid, invalid):
    """The type of an option is a pattern, a list of values, a function or a `Type`."""
    _, cli = await app()
    command = cli.command("test").option("--value <value>", type=type)
    assert str(parse(command, f"--value {valid}")[1]["value"]) == valid
    with pytest.raises(CliSyntaxError, match="invalid value"):
        parse(command, f"--value {invalid}")


# --------------------------------------------------------------------------
# Declaration
# --------------------------------------------------------------------------


async def test_command_name(app):
    """The name is hyphenated."""
    _, cli = await app()
    cli.command("fooBar.bazQux <a>", "description")
    assert (await cli.execute(Input.String("help"))).count("foo-bar") == 0
    assert "description" in await cli.execute(Input.String("foo-bar.baz-qux --help"))


@pytest.mark.parametrize(
    ("source", "options", "message"),
    [
        ("-v", {}, "duplicate option: v"),
        ("-verbose", {}, "invalid option name"),
        ("--range <start> <end>", {}, "option accepts at most one argument"),
        ("--other", {"type": "number"}, "option with type requires argument"),
        ("<value>", {}, "option requires a name"),
    ],
)
async def test_invalid_options(app, source, options, message):
    """A mistake in a declaration is reported at once."""
    _, cli = await app()
    command = cli.command("test").option("-v, --verbose")
    with pytest.raises(TypeError, match=message):
        command.option(source, **options)


# --------------------------------------------------------------------------
# Arguments
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "text", "expected"),
    [
        ("test <name>", "hello", ["hello"]),
        ("test [name]", "", []),
        ("test <src> <dst>", "a.txt b.txt", ["a.txt", "b.txt"]),
        ("test <a:number> <b:number>", "3 -4.5", [3, -4.5]),
        ("test <a> [...rest]", "a b c", ["a", "b", "c"]),
        ("test [...rest]", "", []),
        ("test <a> <rest:text>", "a b  -c", ["a", "b  -c"]),
        ("test <a>", '"-v"', ["-v"]),
        ("test <a>", '""', [""]),
    ],
)
async def test_arguments(app, source, text, expected):
    """Arguments are assigned in order."""
    _, cli = await app()
    assert parse(cli.command(source), text)[0] == expected


@pytest.mark.parametrize(
    ("source", "text", "message"),
    [
        ("test <a> <b>", "x", 'missing arguments: "b"'),
        ("test <a>", "x y", "too many arguments"),
        ("test", "--foo", 'unknown option: "foo"'),
    ],
)
async def test_invalid_arguments(app, source, text, message):
    """A mistake of the user is reported."""
    _, cli = await app()
    with pytest.raises(CliSyntaxError, match=message):
        parse(cli.command(source), text)


# --------------------------------------------------------------------------
# Options
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("--verbose", {"verbose": True, "v": True}),
        ("-v", {"verbose": True, "v": True}),
        ("--output /tmp/out", {"output": "/tmp/out", "o": "/tmp/out"}),
        ("--output=/tmp/out", {"output": "/tmp/out", "o": "/tmp/out"}),
        ("--output=", {"output": "", "o": ""}),
        ("--output -v", {"output": "-v", "o": "-v"}),
        ("-vo a", {"verbose": True, "v": True, "output": "a", "o": "a"}),
        ("-vo=a", {"verbose": True, "v": True, "output": "a", "o": "a"}),
        ("--message hello  world", {"message": "hello  world"}),
        ("--tags a --tags b", {"tags": ["a", "b"]}),
        ("--dry-run", {"dry_run": True}),
        ("--color", {"color": ""}),
        ("--color -v", {"color": "", "verbose": True, "v": True}),
        ("--color red", {"color": "red"}),
    ],
)
async def test_options(app, text, expected):
    """Options are available under all of their names, in snake case."""
    _, cli = await app()
    command = (
        cli.command("test")
        .option("-v, --verbose")
        .option("-o, --output <path>", default=None)
        .option("--message [msg:text]")
        .option("--tags [...tag]")
        .option("--dry-run")
        .option("--color [when]")
    )
    assert parse(command, text)[1] == expected


async def test_negated_options(app):
    """`--no-name` drops an option and its default, unless it is itself an option."""
    _, cli = await app()
    command = cli.command("test").option("-d, --daemon", default=True).option("--auto-restart", default=True)
    assert parse(command, "")[1] == {"d": True, "daemon": True, "auto_restart": True}
    assert parse(command, "--no-daemon --no-auto-restart")[1] == {}
    command = cli.command("other").option("--no-color").option("--color")
    assert parse(command, "--no-color")[1] == {"no_color": True}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", 'missing options: "--port <port:number>"'),
        ("--port", 'option "port" requires a value'),
        ("--port=x", 'invalid value "x" for "port"'),
        ("--port 1 --verbose=no", 'option "verbose" does not accept a value'),
        ("--port 1 -", 'unknown option: ""'),
    ],
)
async def test_invalid_option_values(app, text, message):
    """A mistake of the user is reported."""
    _, cli = await app()
    command = cli.command("test").option("--port <port:number>").option("--verbose")
    with pytest.raises(CliSyntaxError, match=re.escape(message)):
        parse(command, text)


async def test_unknown_options_may_be_allowed(app):
    """Unknown options are collected on request."""
    _, cli = await app()
    command = cli.command("test [a]", unknown_option="allow")
    assert parse(command, "--foo bar --flag --baz=1 -xy z") == ([], {"foo": "bar", "flag": "", "baz": "1", "x": True, "y": "z"})


async def test_negative_numbers(app):
    """A negative number is an argument, unless it is the name of an option or reserved for them."""
    _, cli = await app()
    assert parse(cli.command("a <n:number>"), "-5")[0] == [-5]
    assert parse(cli.command("b").option("-5"), "-5")[1] == {"5": True}
    with pytest.raises(CliSyntaxError, match='unknown option: "5"'):
        parse(cli.command("c <n:number>", unknown_negative="option"), "-5")


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------


async def run(cli, text):
    """Execute a line of text."""
    return await cli.execute(Input.String(text))


async def test_execute(app):
    """The action receives the parsed input, followed by the arguments."""
    _, cli = await app()

    @cli.command("greet <name>").option("-l, --loud").action
    def greet(argv, name):
        """Greet someone."""
        assert argv.args == [name]
        return name.upper() if argv.options.get("loud") else name

    assert greet is not None
    assert await run(cli, "greet alice") == "alice"
    assert await run(cli, "greet alice --loud") == "ALICE"
    assert await cli.execute(Input.Argv(["greet", "alice bob"])) == "alice bob"


async def test_execute_asynchronous_action(app):
    """An action may be asynchronous, or missing."""
    _, cli = await app()

    async def action(argv):
        """Return after a while."""
        await asyncio.sleep(0)
        return "done"

    cli.command("wait").action(action)
    cli.command("noop")
    assert await run(cli, "wait") == "done"
    assert await run(cli, "noop") is None


async def test_greedy_argument_of_argv(app):
    """The first token of a greedy argument is not lost while looking for a subcommand."""
    _, cli = await app()
    cli.command("say <text:text>").action(lambda argv, text: text)
    assert await cli.execute(Input.Argv(["say", "hello", "world"])) == "hello world"


async def test_unknown_command(app):
    """The error names the command."""
    _, cli = await app()
    with pytest.raises(CliSyntaxError, match='command "nothing" not found'):
        await run(cli, "nothing")


async def test_subcommands(app):
    """The deepest matching subcommand is executed."""
    _, cli = await app()
    cli.command("a [arg]").action(lambda argv, *args: ("a", *args))
    cli.command("a.b").option("-v").action(lambda argv: ("b", *argv.options))
    cli.command("a.b.c <arg>").action(lambda argv, arg: ("c", arg))
    assert await run(cli, "a") == ("a",)
    assert await run(cli, "a x") == ("a", "x")
    assert await run(cli, "a b -v") == ("b", "v")
    assert await run(cli, "a b c d") == ("c", "d")
    with pytest.raises(CliSyntaxError, match="unknown command") as info:
        await run(cli, "a b x")
    assert info.value.command == "a.b"


async def test_aliases(app):
    """An alias may preset arguments and options, and is removed with the command."""
    _, cli = await app()
    command = cli.command("install [...names]").option("--save")
    command.action(lambda argv, *names: (names, argv.options.get("save", False)))
    command.alias("i")
    dispose = command.alias("add", args=["first"], options={"save": True})
    assert await run(cli, "i a") == (("a",), False)
    assert await run(cli, "add a") == (("first", "a"), True)
    # the preset values are not changed by an execution
    assert await run(cli, "add b") == (("first", "b"), True)
    dispose()
    with pytest.raises(CliSyntaxError):
        await run(cli, "add")
    command.dispose()
    for name in ("i", "install"):
        with pytest.raises(CliSyntaxError):
            await run(cli, name)


async def test_replaced_command_survives_the_disposal_of_the_old_one(app):
    """Reloading a component may register the new command first."""
    _, cli = await app()
    old = cli.command("test")
    cli.command("test").action(lambda argv: "new")
    old.dispose()
    assert await run(cli, "test") == "new"


async def test_command_belongs_to_the_caller(app):
    """A command, and an option added to it by another component, are removed on unload."""
    ctx, cli = await app()

    def owner(ctx):
        """Register a command, and share it as a service."""
        ctx.provide("command", ctx.std.cli.command("test"))

    def extension(ctx):
        """Extend the command."""
        ctx.command.option("--extra")

    fiber = ctx.use(Component.define(owner, inject=["std:cli"]))
    await fiber
    other = ctx.inject(["command"], extension)
    await other
    await run(cli, "test --extra")
    await other.dispose()
    with pytest.raises(CliSyntaxError, match="unknown option"):
        await run(cli, "test --extra")
    await fiber.dispose()
    with pytest.raises(CliSyntaxError, match="not found"):
        await run(cli, "test")


# --------------------------------------------------------------------------
# Arguments of the process
# --------------------------------------------------------------------------


async def test_execute_argv(app, capsys):
    """The output is printed."""
    _, cli = await app()
    cli.command("hello").action(lambda argv: "world")
    cli.command("silent")
    await cli.execute_argv(["hello"])
    await cli.execute_argv(["silent"])
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("world\n", "")


async def test_execute_argv_with_a_mistake(app, capsys):
    """A mistake of the user is explained without a traceback, and the process exits with 1."""
    _, cli = await app(name="demo")
    cli.command("hello <name>").option("-v")
    with pytest.raises(SystemExit) as info:
        await cli.execute_argv(["hello"])
    assert info.value.code == 1
    assert capsys.readouterr().err.splitlines() == [
        'Error: missing arguments: "name"', "",
        "Usage: demo hello [OPTIONS] <name>", "",
        "For more information, try '--help'.",
    ]  # fmt: skip


async def test_execute_argv_with_a_failing_action(app, capsys):
    """Another error is printed with its traceback."""
    _, cli = await app()

    @cli.command("fail").action
    def fail(argv):
        """Raise."""
        raise ValueError("broken")

    with pytest.raises(SystemExit):
        await cli.execute_argv(["fail"])
    error = capsys.readouterr().err
    assert error.startswith("Traceback") and error.endswith("ValueError: broken\n")


# --------------------------------------------------------------------------
# Config files
# --------------------------------------------------------------------------


class Host:
    """A config loader whose components settle on demand."""

    def __init__(self):
        """Create a loader that has not settled."""
        self.gate = asyncio.get_running_loop().create_future()

    async def settle(self):
        """Wait for the components."""
        await self.gate


async def test_argv_is_executed_once_the_host_settles(monkeypatch):
    """Every component of the config file may register commands first."""
    calls = []

    async def execute_argv(self):
        """Record the call."""
        calls.append(1)

    monkeypatch.setattr(Cli, "execute_argv", execute_argv)
    root = Context()
    root[HOST_KEY] = host = Host()
    cli = await root.use(Cli)
    assert not calls
    host.gate.set_result(None)
    await cli.execution
    assert calls == [1]


@pytest.mark.parametrize("failure", [True, False])
async def test_argv_is_not_executed_after_a_failure_or_unload(monkeypatch, failure):
    """Commands do not run if the components fail, or are unloaded before."""
    calls = []

    async def execute_argv(self):
        """Record the call."""
        calls.append(1)

    monkeypatch.setattr(Cli, "execute_argv", execute_argv)
    root = Context()
    root[HOST_KEY] = host = Host()
    fiber = root.use(Cli)
    cli = await fiber
    if failure:
        host.gate.set_exception(ValueError("failed"))
    else:
        await fiber.dispose()
        host.gate.set_result(None)
    await asyncio.wait({cli.execution})
    assert not calls


async def test_no_execution_without_host():
    """An application without config file calls `execute_argv()` itself."""
    root = Context()
    assert (await root.use(Cli)).execution is None
    root = Context()
    root[HOST_KEY] = object()
    assert (await root.use(Cli)).execution is None
