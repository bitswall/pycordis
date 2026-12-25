"""The help, ported from upstream `packages/cli/src/help.ts`."""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from .command import Argv, Command
from .style import measure, pad, style

if TYPE_CHECKING:
    from .cli import Cli
    from .parser import Input, Token

# Options that show the help of any command.
_FLAGS = ("-h", "--help")


def apply(cli: Cli) -> None:
    """Add the command `help`, the option `--help`, and the usage shown after a mistake.

    Args:
        cli: the service.
    """

    def show(argv: Argv, *names: str) -> str:
        """Run the command `help`.

        Args:
            argv: parsed input.
            names: names of a command and its subcommands.
        """
        # Whether to list what is hidden.
        show_hidden = argv.options.get("show_hidden", False)
        if not names:
            return _show_list(cli, show_hidden)
        # The command to describe.
        command = _resolve(cli, names)
        if command is None:
            return f"{style(cli.t("error.prefix"), "1;31")} {cli.t("error.command_not_found", name=names[0])}"
        return _show_command(cli, command, show_hidden)

    # The command.
    command = cli.command("help [...command]", cli.t.lazy("help.description"))
    command.option("-H, --show-hidden", cli.t.lazy("help.show_hidden")).action(show)

    def on_execute(input: Input) -> str | None:
        """Show the help instead of executing a command, if it is requested.

        Args:
            input: tokens entered by the user.
        """
        # All tokens, which are pushed back unless the help is shown.
        tokens: list[Token] = []
        while not input.is_empty():
            tokens.append(input.next())
        # Root command.
        root = cli._aliases.get("")
        if not tokens:
            if root is None:
                return _show_list(cli)
            # A root command that needs nothing, and has no subcommand besides the help, is executed.
            others = [command for command in get_subcommands(cli, "") if command.name != "help"]
            return _show_command(cli, root) if others and not any(param.required for param in root.arguments) else None
        if any(token.quotes is None and token.content in _FLAGS for token in tokens):
            # Names of the command.
            names = [token.content for token in tokens if token.content not in _FLAGS]
            # The command to describe.
            command = _resolve(cli, names) if names else None
            command = command or root
            return _show_list(cli) if command is None else _show_command(cli, command)
        for token in reversed(tokens):
            input.unshift(token)
        return None

    def on_error(name: str, next: Callable[[], str]) -> str:
        """Add the usage to the message of a mistake.

        Args:
            name: name of the command, which is empty if it is unknown.
            next: returns the message.
        """
        # Parts of the output, separated by empty lines.
        parts = [next()]
        # The command.
        command = cli._aliases.get(name)
        if command is not None:
            parts.append(_format_usage(cli, command, False, sys.stderr))
        parts.append(cli.t("help.hint", option=style("'--help'", "1;36", sys.stderr)))
        return "\n\n".join(parts)

    cli.on("execute", on_execute)
    cli.on("error", on_error)


def _resolve(cli: Cli, names: Sequence[str]) -> Command | None:
    """Find a command, ignoring the names that do not belong to a subcommand.

    Args:
        cli: the service.
        names: name of the command, followed by those of its subcommands.
    """
    # Command found so far.
    command = cli._aliases.get(names[0])
    if command is None:
        return None
    for name in names[1:]:
        # Subcommand with this name.
        child = cli._aliases.get(f"{command.name}.{name}")
        if child is None:
            break
        command = child
    return command


def get_subcommands(cli: Cli, parent: str, show_hidden: bool = False) -> list[Command]:
    """Return the direct subcommands of a command, ordered by name.

    Args:
        cli: the service.
        parent: name of the command, or an empty string for the top level.
        show_hidden: whether to include hidden commands.
    """
    # Start of the names of the subcommands.
    prefix = f"{parent}." if parent else ""
    # The subcommands.
    commands = [
        command
        for command in cli._commands
        if command.name != parent and command.name.startswith(prefix) and "." not in command.name[len(prefix) :]
        if show_hidden or not command.config.hidden
    ]
    return sorted(commands, key=lambda command: command.name)


def _format_table(rows: Sequence[tuple[str, Any]]) -> list[str]:
    """Format two columns.

    Args:
        rows: names and descriptions.
    """
    # Width of the first column.
    width = max(measure(name) for name, _ in rows) + 4
    return [
        "  " + style(name, "1;36") + (pad(name, width)[len(name) :] + str(description) if description else "")
        for name, description in rows
    ]


def _format_commands(cli: Cli, commands: Sequence[Command]) -> list[str]:
    """Format a list of commands.

    Args:
        cli: the service.
        commands: commands with a common parent.
    """
    # Name without the parent, and description of each command.
    rows = [(command.name.rpartition(".")[2], command.description) for command in commands]
    return [style(cli.t("help.commands"), "1;32"), *_format_table(rows)]


def _show_list(cli: Cli, show_hidden: bool = False) -> str:
    """Format the list of all commands.

    Args:
        cli: the service.
        show_hidden: whether to include hidden commands.
    """
    # Name of the program.
    program = f"{cli.config['name']} " if cli.config.get("name") else ""
    return "\n".join([
        f"{style(cli.t("help.usage"), '1;32')} {program}<COMMAND> [OPTIONS]", "",
        *_format_commands(cli, get_subcommands(cli, "", show_hidden)), "",
        cli.t("help.more", command=style("'<command> --help'", "1;36")),
    ])  # fmt: skip


def _format_usage(cli: Cli, command: Command, show_hidden: bool = False, stream: Any = None) -> str:
    """Format the usage of a command.

    Args:
        cli: the service.
        command: the command.
        show_hidden: whether to include hidden options and commands.
        stream: stream to which the text is written.
    """
    # Name of the program, and names of the command and its parents.
    name = " ".join(part for part in (cli.config.get("name"), *command.name.split(".")) if part)
    # Words of the usage.
    parts = [style(cli.t("help.usage"), "1;32", stream)]
    if name:
        parts.append(style(name, "1;36", stream))
    if any(show_hidden or not option.hidden for option in command.options):
        parts.append(style("[OPTIONS]", "36", stream))
    if get_subcommands(cli, command.name, show_hidden):
        parts.append(style("[COMMAND]", "36", stream))
    return " ".join([*parts, *map(str, command.arguments)])


def _show_command(cli: Cli, command: Command, show_hidden: bool = False) -> str:
    """Format the help of a command.

    Args:
        cli: the service.
        command: the command.
        show_hidden: whether to include hidden options and commands.
    """
    # Lines of the help.
    lines = [str(command.description), ""] if command.description else []
    lines.append(_format_usage(cli, command, show_hidden))
    if command.arguments:
        lines += ["", style(cli.t("help.arguments"), "1;32"), *_format_table([(str(param), "") for param in command.arguments])]
    # Options to list.
    options = [(option.source, option.description) for option in command.options if show_hidden or not option.hidden]
    if options:
        lines += ["", style(cli.t("help.options"), "1;32"), *_format_table(options)]
    # Subcommands to list.
    commands = get_subcommands(cli, command.name, show_hidden)
    if commands:
        lines += ["", *_format_commands(cli, commands)]
    if command.aliases:
        lines += ["", f"{style(cli.t("help.aliases"), '1;32')} {', '.join(command.aliases)}"]
    return "\n".join(lines)
