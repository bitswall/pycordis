"""Commands, ported from upstream `packages/cli/src/command.ts`."""

from __future__ import annotations

import math  # recognizes numbers
import re  # splits declarations
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pycordis import Context, Disposer, Tracker, unwrap
from pycordis.utils import is_pending
from pycordis_i18n import Pack, Text, Translator

from .parser import Input

if TYPE_CHECKING:
    from .cli import Cli

# Texts of this package.
TEXTS = Pack(__file__)

# Marks an option without default.
_MISSING: Any = object()

# Name at the start of an option declaration, with the separator after it.
_OPTION_NAME = re.compile(r"(-+)([^\s,<\[]+)[,\s]*")


class CliSyntaxError(Exception):
    """The user made a mistake in a command line."""

    def __init__(self, message: str, *, excess: str | None = None) -> None:
        """Create an error.

        Args:
            message: description of the mistake.
            excess: first argument that the command does not accept, if that is the mistake.
        """
        super().__init__(message)
        self.excess = excess
        # Name of the command, once it is known.
        self.command = ""


class ExpectedError(ValueError):
    """A value does not have the type of an argument. The text is chosen once the language is known."""

    def __init__(self, text: Callable[[Translator], str]) -> None:
        """Create an error.

        Args:
            text: returns the description of what is expected.
        """
        super().__init__()
        self.text = text


@dataclass(slots=True, frozen=True)
class Type:
    """A type of arguments and options."""

    # Converts the text, and raises a `ValueError` that describes what is expected.
    parse: Callable[[str], Any] = str
    # Whether the value extends to the end of the input.
    greedy: bool = False


# Forms in which a type may be given: a name, a pattern, a list of values, a function, or a `Type`.
type TypeInit = str | re.Pattern[str] | Sequence[str] | Callable[[str], Any] | Type


@dataclass(slots=True, frozen=True)
class Param:
    """An argument of a command, or the value of an option."""

    # Name shown to the user.
    name: str
    # Type of the value.
    type: Type
    # Whether it accepts any number of values, written as `...name`.
    variadic: bool
    # Whether it must be given, written as `<name>` rather than `[name]`.
    required: bool

    def parse(self, text: str, t: Translator, name: str | None = None) -> Any:
        """Convert a value, and raise a `CliSyntaxError` if it is invalid.

        Args:
            text: text entered by the user.
            t: returns the texts of this package.
            name: name shown in the error, if it differs from that of the parameter.
        """
        try:
            return self.type.parse(text)
        except ValueError as error:
            # What is expected.
            reason = error.text(t) if isinstance(error, ExpectedError) else str(error)
            raise CliSyntaxError(t("error.invalid_value", value=text, name=name or self.name, reason=reason)) from error

    def __str__(self) -> str:
        """Format the parameter without its type."""
        # Text within the brackets.
        text = f"...{self.name}" if self.variadic else self.name
        return f"<{text}>" if self.required else f"[{text}]"


@dataclass(slots=True, eq=False)
class Option:
    """An option of a command."""

    # Declaration, such as `-p, --port <port:number>`.
    source: str
    # Description shown in the help.
    description: str | Text
    # Names without leading hyphens, in snake case.
    names: list[str]
    # Value of the option, or `None` if it is a flag.
    param: Param | None
    # Value used if the option is not given.
    default: Any
    # Whether to omit the option in the help.
    hidden: bool


@dataclass(slots=True, frozen=True)
class CommandConfig:
    """Behavior of a command."""

    # Whether `-1` is an unknown `option` instead of a `string`.
    unknown_negative: str = "string"
    # Whether to `allow` unknown options or to raise an `error`.
    unknown_option: str = "error"
    # Whether to omit the command in the help.
    hidden: bool = False


@dataclass(slots=True, frozen=True)
class CommandAlias:
    """Another name of a command."""

    # Arguments placed before those of the user.
    args: Sequence[Any] = ()
    # Options that the user may override.
    options: Mapping[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class Argv:
    """The parsed input of a command."""

    # Values of the arguments.
    args: list[Any]
    # Values of the options under each of their names. An option that is not given is missing.
    options: dict[str, Any]
    # The command.
    command: Command


def _is_number(text: str) -> bool:
    """Return whether `text` is a finite number.

    Args:
        text: any text.
    """
    try:
        return math.isfinite(float(text))
    except ValueError:
        return False


class Command:
    """A command, created by `ctx.std.cli.command()`.

    Whatever a component adds to a command is removed when that component unloads.
    """

    # Effects belong to the accessing context.
    __cordis_tracker__ = Tracker(property="ctx")

    def __init__(
        self, cli: Cli, ctx: Context, name: str, arguments: list[Param], description: str | Text, config: CommandConfig
    ) -> None:
        """Register a command.

        Args:
            cli: the service itself.
            ctx: context that owns the command.
            name: full name, in which a dot precedes the name of a subcommand.
            arguments: declared arguments, in order.
            description: summary shown in the help.
            config: behavior of the command.
        """
        self.ctx = ctx
        self.name = name
        self.arguments = arguments
        self.description = description
        self.config = config
        self._cli = cli
        # Declared options by name.
        self._options: dict[str, Option] = {}
        # Names of the command, including its own.
        self._aliases: dict[str, CommandAlias] = {}
        # Handler set by `action()`.
        self._action: Callable[..., Any] | None = None

        def setup() -> Iterator[Any]:
            """Register the command and its name."""
            cli._commands[self] = None
            yield lambda: cli._commands.pop(self, None) and None
            yield self.alias(name)

            def remove_aliases() -> None:
                """Remove the names that other components added."""
                for alias in list(self._aliases):
                    self._remove_alias(alias)

            yield remove_aliases

        # Removes the command and all of its names.
        self.dispose: Disposer = ctx.effect(setup, "ctx.std.cli.command()")

    @property
    def options(self) -> list[Option]:
        """Declared options, in order."""
        return list(dict.fromkeys(self._options.values()))

    @property
    def aliases(self) -> list[str]:
        """Further names of the command, in order."""
        return [name for name in self._aliases if name != self.name]

    def _remove_alias(self, name: str) -> None:
        """Remove a name, unless another command has taken it over.

        Args:
            name: the name.
        """
        self._aliases.pop(name, None)
        if self._cli._aliases.get(name) is unwrap(self):
            del self._cli._aliases[name]

    def alias(self, name: str, *, args: Sequence[Any] = (), options: Mapping[str, Any] | None = None) -> Disposer:
        """Add another name.

        Args:
            name: the full name.
            args: arguments placed before those of the user.
            options: options that the user may override.

        Returns:
            a disposer that removes the name.
        """

        def setup() -> Callable[[], None]:
            """Register the name and return the inverse."""
            self._aliases[name] = CommandAlias(args, options or {})
            self._cli._aliases[name] = unwrap(self)
            return lambda: self._remove_alias(name)

        return self.ctx.effect(setup, "command.alias()")

    def option(
        self,
        source: str,
        description: str | Text = "",
        *,
        type: TypeInit | None = None,
        default: Any = _MISSING,
        hidden: bool = False,
    ) -> Command:
        """Add an option, and return the command.

        Args:
            source: names and value, such as `-f, --force` or `--port <port:number>`.
                With `<port>` the option must be given, unless it has a default.
            description: summary shown in the help.
            type: type of the value, instead of a name in the declaration.
            default: value used if the option is not given; `None` stands for no value.
            hidden: whether to omit the option in the help.
        """
        # Part of the declaration that has not been read.
        rest = source.strip()
        # Names of the option.
        names: list[str] = []
        while match := _OPTION_NAME.match(rest):
            if len(match[2]) > 1 and match[1] == "-":
                raise TypeError(f"invalid option name: {match[1]}{match[2]}")
            names.append(match[2].replace("-", "_"))
            rest = rest[match.end() :]
        if not names:
            raise TypeError("option requires a name")
        # Value of the option.
        params = self._cli._parse_params(rest, type)
        if len(params) > 1:
            raise TypeError("option accepts at most one argument")
        if type is not None and not params:
            raise TypeError("option with type requires argument")
        # Names that are already taken.
        conflicts = [name for name in names if name in self._options]
        if conflicts:
            raise TypeError(f"duplicate option: {', '.join(conflicts)}")
        # The new option.
        option = Option(source.strip(), description, names, params[0] if params else None, default, hidden)

        def setup() -> Callable[[], None]:
            """Register the option and return the inverse."""
            self._options.update(dict.fromkeys(names, option))

            def remove() -> None:
                """Remove the option."""
                for name in names:
                    self._options.pop(name, None)

            return remove

        self.ctx.effect(setup, "command.option()")
        return self

    def action[F: Callable[..., Any]](self, action: F) -> F:
        """Set the function that runs the command, and return it, so that this method is also a decorator.

        Args:
            action: called with the `Argv`, followed by the arguments. It may be
                asynchronous. The result is printed unless it is `None`.
        """
        self._action = action
        return action

    # ----------------------------------------------------------------------
    # Parsing
    # ----------------------------------------------------------------------

    def _is_value(self, text: str, quoted: bool) -> bool:
        """Return whether a token is a value rather than an option.

        Args:
            text: the token.
            quoted: whether the token was in quotes.
        """
        return (
            quoted
            or not text.startswith("-")
            or (_is_number(text) and self.config.unknown_negative != "option" and text[1:] not in self._options)
        )

    def _read_value(self, input: Input, name: str, option: Option | None) -> str:
        """Read the value of an option from the following tokens.

        Args:
            input: tokens after the option.
            name: name of the option.
            option: the option, or `None` if it is unknown.
        """
        if option is not None and option.param is None:
            return ""
        # Whether a value must follow.
        required = option is not None and option.param is not None and option.param.required
        if input.is_empty():
            if required:
                raise CliSyntaxError(self._cli.t("error.requires_value", name=name))
            return ""
        if option is not None and option.param is not None and option.param.type.greedy:
            return input.drain()
        # The following token.
        token = input.next()
        if required or self._is_value(token.content, token.quotes is not None):
            return token.content
        input.unshift(token)
        return ""

    def parse(self, input: Input, args: Sequence[Any] = (), options: Mapping[str, Any] | None = None) -> Argv:
        """Parse the arguments and options, and raise a `CliSyntaxError` for a mistake.

        Args:
            input: tokens after the name of the command.
            args: arguments placed before those of the input.
            options: options that the input may override.
        """
        # Result of the parsing.
        argv = Argv(list(args), {}, unwrap(self))
        # Values of the options, where `None` stands for a negated option.
        values: dict[Option, Any] = {}
        while not input.is_empty():
            # Argument to which a value belongs.
            param = self._get_param(len(argv.args))
            if param is not None and param.type.greedy:
                argv.args.append(param.parse(input.drain(), self._cli.t))
                break
            # The next token.
            content, quotes = input.next()
            if self._is_value(content, quotes is not None):
                if param is None:
                    raise CliSyntaxError(self._cli.t("error.too_many"), excess=content)
                argv.args.append(param.parse(content, self._cli.t))
                continue
            self._parse_option(content, input, values, argv.options)
        # Arguments that must be given.
        missing = [param.name for param in self.arguments[len(argv.args) :] if param.required]
        if missing:
            raise CliSyntaxError(self._cli.t("error.missing_arguments", names=", ".join(f'"{name}"' for name in missing)))
        # Options that must be given.
        absent = []
        # Options set by an alias.
        preset = options or {}
        for option in self.options:
            # Value entered by the user.
            value = values.get(option, _MISSING)
            if value is _MISSING:
                value = next((preset[name] for name in option.names if name in preset), option.default)
            if value is _MISSING:
                if option.param is not None and option.param.required:
                    absent.append(option.source)
            elif value is not None:
                argv.options.update(dict.fromkeys(option.names, value))
        if absent:
            raise CliSyntaxError(self._cli.t("error.missing_options", names=", ".join(f'"{source}"' for source in absent)))
        return argv

    def _get_param(self, index: int) -> Param | None:
        """Return the declared argument for a value, or `None` if there are too many.

        Args:
            index: position of the value.
        """
        if index < len(self.arguments):
            return self.arguments[index]
        return self.arguments[-1] if self.arguments and self.arguments[-1].variadic else None

    def _parse_option(self, content: str, input: Input, values: dict[Option, Any], unknown: dict[str, Any]) -> None:
        """Parse an option, or several short ones such as `-abc value`.

        Args:
            content: token that starts with a hyphen.
            input: tokens after the option.
            values: receives the values of the known options.
            unknown: receives the values of the unknown options, if they are allowed.
        """
        # Name, and value after an equal sign.
        text, separator, value = content.lstrip("-").partition("=")
        # Whether this is a single option with a long name.
        long = content.startswith("--")
        # Names of the options, of which the last one receives the value.
        names = [text.replace("-", "_")] if long or not text else list(text)
        # Option that receives the value.
        last = self._options.get(names[-1])
        if long and last is None and not separator and names[0].startswith("no_") and names[0][3:] in self._options:
            values[self._options[names[0][3:]]] = None
            return
        if last is None and self.config.unknown_option != "allow":
            raise CliSyntaxError(self._cli.t("error.unknown_option", name=names[-1]))
        if separator and last is not None and last.param is None:
            raise CliSyntaxError(self._cli.t("error.no_value", name=names[-1]))
        if not separator:
            value = self._read_value(input, names[-1], last)
        for index, name in enumerate(names):
            # Whether the value belongs to this option.
            final = index == len(names) - 1
            # The declared option.
            option = self._options.get(name)
            if option is None:
                if self.config.unknown_option != "allow":
                    raise CliSyntaxError(self._cli.t("error.unknown_option", name=name))
                unknown[name] = value if final else True
            elif option.param is None:
                values[option] = True
            else:
                if not final and option.param.required:
                    raise CliSyntaxError(self._cli.t("error.requires_value", name=name))
                # Converted value; an optional value that is omitted is an empty string.
                parsed = option.param.parse(value, self._cli.t, name) if final and (value or separator or option.param.required) else ""
                if option.param.variadic:
                    values.setdefault(option, []).append(parsed)
                else:
                    values[option] = parsed

    async def execute(self, argv: Argv) -> Any:
        """Run the action and return its result.

        Args:
            argv: result of `parse()`.
        """
        if self._action is None:
            return None
        # Result of the action.
        result = self._action(argv, *argv.args)
        return await result if is_pending(result) else result
