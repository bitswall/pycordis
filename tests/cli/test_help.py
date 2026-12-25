"""Tests of the help, ported from upstream `packages/cli/tests/help.spec.ts`."""

import pytest
from pycordis_cli import CliSyntaxError, Input


async def run(cli, text):
    """Execute a line of text."""
    return await cli.execute(Input.String(text))


async def test_command_list(app):
    """Commands are listed in order; hidden ones only on request."""
    _, cli = await app(name="demo")
    cli.command("zoo", "Last")
    cli.command("bar <name>", "First")
    cli.command("bar.sub", "Nested")
    cli.command("secret", "Hidden", hidden=True)
    expected = [
        "Usage: demo <COMMAND> [OPTIONS]", "",
        "Commands:",
        "  bar     First",
        "  help    Print help for a command",
        "  zoo     Last", "",
        "See '<command> --help' for more information on a specific command.",
    ]  # fmt: skip
    assert (await run(cli, "help")).splitlines() == expected
    assert (await run(cli, "")).splitlines() == expected
    assert (await run(cli, "--help")).splitlines() == expected
    assert "  secret    Hidden" in (await run(cli, "help -H")).splitlines()


async def test_command_help(app):
    """The help of a command describes its arguments, options, subcommands and aliases."""
    _, cli = await app(name="demo")
    command = cli.command("deploy <target> [...files]", "Deploy something")
    command.option("-p, --port <port:number>", "Port number", default=80).option("-f, --force").option("--internal", hidden=True)
    command.alias("d")
    command.action(lambda argv, *args: "deployed")
    cli.command("deploy.status", "Show the status")
    expected = [
        "Deploy something", "",
        "Usage: demo deploy [OPTIONS] [COMMAND] <target> [...files]", "",
        "Arguments:",
        "  <target>",
        "  [...files]", "",
        "Options:",
        "  -p, --port <port:number>    Port number",
        "  -f, --force", "",
        "Commands:",
        "  status    Show the status", "",
        "Aliases: d",
    ]  # fmt: skip
    for text in ("help deploy", "deploy --help", "deploy -h", "deploy x -h --force"):
        assert (await run(cli, text)).splitlines() == expected
    assert "--internal" in await run(cli, "help -H deploy")
    assert "Show the status" in await run(cli, "help deploy status")
    assert await run(cli, "deploy '--help'") == "deployed"


async def test_help_of_unknown_command(app):
    """An unknown name is reported."""
    _, cli = await app()
    assert await run(cli, "help nothing") == 'Error: command "nothing" not found'


async def test_root_command(app):
    """A root command has options of its own, and shows its help without input."""
    _, cli = await app(name="demo")
    root = cli.command("", "My application").option("-v, --version", "Show version")
    root.action(lambda argv: "v1.0.0" if argv.options.get("version") else None)
    cli.command("run", "Run the app").action(lambda argv: "running")
    text = await run(cli, "")
    assert "My application" in text and "Usage: demo [OPTIONS] [COMMAND]" in text and "  run     Run the app" in text
    assert await run(cli, "--help") == text
    assert await run(cli, "-v") == "v1.0.0"
    assert await run(cli, "run") == "running"
    with pytest.raises(CliSyntaxError, match="unknown command"):
        await run(cli, "rnu")


async def test_too_many_arguments(app):
    """The message mentions commands only if there are subcommands."""
    _, cli = await app()
    cli.command("tool")
    cli.command("tool.build")
    cli.command("plain")
    # shares a prefix, but is not a subcommand
    cli.command("plain-text")
    with pytest.raises(CliSyntaxError, match="unknown command"):
        await run(cli, "tool x")
    with pytest.raises(CliSyntaxError, match="too many arguments"):
        await run(cli, "plain x")


async def test_color(app, monkeypatch):
    """Colors are used if the terminal supports them."""
    _, cli = await app()
    assert "\x1b" not in await run(cli, "help")
    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert "\x1b[1;32mUsage:\x1b[0m" in await run(cli, "help")
