"""The command line service, ported from upstream `packages/cli/src/index.ts`."""

from __future__ import annotations

import asyncio  # runs the arguments of the process
import datetime
import math  # rejects infinite numbers
import re  # finds the parameters of a declaration
import sys
import traceback  # prints errors
from collections.abc import Callable, Sequence
from typing import Any

from pycordis import Context, Disposer, EventEmitter, Result, Service, Symbol, unwrap
from pycordis.utils import CAUGHT, hyphenate, spawn
from pycordis_i18n import Text, Translator

from . import help
from .command import TEXTS, CliSyntaxError, Command, CommandConfig, ExpectedError, Param, Type, TypeInit
from .parser import Input
from .style import style

# Parameter in a declaration: `<name>` or `[name]`.
_BRACKETS = re.compile(r"<([^<>]+)>|\[([^\[\]]+)\]")


def _parse_number(text: str) -> int | float:
    """Convert a finite number.

    Args:
        text: text entered by the user.
    """
    try:
        return int(text)
    except ValueError:
        pass
    try:
        # A number with a fraction or an exponent.
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise ExpectedError(lambda t: t("expected.number"))
    return value


def _integer(description: Callable[[Translator], str], minimum: float) -> Callable[[str], int]:
    """Create a function that converts an integer.

    Args:
        description: returns what is expected, for the error message.
        minimum: least value.
    """

    def parse(text: str) -> int:
        """Convert an integer.

        Args:
            text: text entered by the user.
        """
        try:
            # The number.
            value = int(text)
        except ValueError:
            pass
        else:
            if value >= minimum:
                return value
        raise ExpectedError(description)

    return parse


def _parse_date(text: str) -> datetime.datetime:
    """Convert a date, a date with time, or a time of today.

    Args:
        text: text in ISO 8601 format.
    """
    try:
        return datetime.datetime.fromisoformat(text)
    except ValueError:
        pass
    try:
        return datetime.datetime.combine(datetime.date.today(), datetime.time.fromisoformat(text))
    except ValueError:
        raise ExpectedError(lambda t: t("expected.date")) from None


# Built-in types by name.
_TYPES = {
    "string": Type(),
    "text": Type(greedy=True),
    "boolean": Type(lambda text: True),
    "number": Type(_parse_number),
    "integer": Type(_integer(lambda t: t("expected.integer"), -math.inf)),
    "posint": Type(_integer(lambda t: t("expected.posint"), 1)),
    "natural": Type(_integer(lambda t: t("expected.natural"), 0)),
    "date": Type(_parse_date),
}


class CliSchema:
    """Validator of the options of `Cli`."""

    @staticmethod
    def validate(value: Any) -> Result:
        """Validate the options.

        Args:
            value: raw options, all of which may be omitted.
        """
        # The options.
        options = {} if value is None else value
        if not isinstance(options, dict) or options.keys() - {"name"}:
            return Result(issues=[{"message": 'expect a map with the option "name" only', "path": ()}])
        if not isinstance(options.get("name", ""), str):
            return Result(issues=[{"message": "name must be a string", "path": ("name",)}])
        return Result(options)


class Cli(Service):
    """The service `std:cli`, which registers and executes commands.

    Its only option is `name`, the name of the program shown in the help.

    When declared in a config file, it executes the arguments of the process
    once all components of the file have loaded. Its events are:

    - `execute(input)`: dispatched with `bail` before a command is looked up;
      a result other than `None` is used instead of executing a command;
    - `error(command, next)`: dispatched with `cascade` to format a mistake of
      the user, where `next()` returns the message.
    """

    # Name of the component.
    name = "cli"
    # Validator of the options.
    Config = CliSchema

    def __init__(self, ctx: Context, config: dict[str, Any] | None = None) -> None:
        """Provide the service.

        Args:
            ctx: context of the component.
            config: options, see the class.
        """
        super().__init__(ctx, "std:cli")
        self.config = config or {}
        # Returns the texts of this package.
        self.t = TEXTS.bind(ctx)
        # Emitter of the events above.
        self._events = EventEmitter(ctx, label="ctx.std.cli")
        # Types by name.
        self._types: dict[str, Type] = dict(_TYPES)
        # Registered commands, in order.
        self._commands: dict[Command, None] = {}
        # Commands by each of their names.
        self._aliases: dict[str, Command] = {}
        # Execution of the arguments of the process, if this component is declared in a config file.
        self.execution: asyncio.Task[None] | None = None
        help.apply(self)

        # Loader of the config file; the key is that of `Spec.host_key`, without depending on the package.
        host = ctx[Symbol.for_("cordis.spec.host")]
        if hasattr(host, "settle"):
            ctx.effect(lambda: self._execute_after(host), "ctx.std.cli.execution")

    def _execute_after(self, host: Any) -> Callable[[], None]:
        """Execute the arguments of the process once the components of a config file have loaded.

        Args:
            host: loader of the config file.

        Returns:
            a disposer that prevents the execution if it has not started.
        """
        # Whether the component is still loaded.
        active = True

        async def run() -> None:
            """Wait for the components, whose errors are reported by the loader."""
            try:
                await host.settle()
            except CAUGHT:
                return
            if active:
                await self.execute_argv()

        def cancel() -> None:
            """Prevent the execution."""
            nonlocal active
            active = False

        self.execution = spawn(run())
        return cancel

    # ----------------------------------------------------------------------
    # Registration
    # ----------------------------------------------------------------------

    def define(self, name: str, parse: Callable[[str], Any], *, greedy: bool = False) -> Disposer:
        """Define a type for use in declarations.

        Args:
            name: name of the type.
            parse: converts the text, and raises a `ValueError` that describes what is expected.
            greedy: whether the value extends to the end of the input.

        Returns:
            a disposer that removes the type.
        """

        def setup() -> Callable[[], None]:
            """Register the type and return the inverse."""
            if name in self._types:
                raise ValueError(f'type "{name}" is already defined')
            self._types[name] = Type(parse, greedy)
            return lambda: self._types.pop(name) and None

        return self.ctx.effect(setup, "ctx.std.cli.define()")

    def _parse_type(self, type: TypeInit) -> Type:
        """Resolve a type.

        Args:
            type: name, pattern, list of values, function, or `Type`.
        """
        if isinstance(type, Type):
            return type
        if isinstance(type, str):
            if type not in self._types:
                raise ValueError(f'unknown type "{type}"')
            return self._types[type]
        if callable(type):
            return Type(type)
        if isinstance(type, re.Pattern):
            # Condition for a value to be accepted, and its description.
            accept, expected = type.search, lambda t: t("expected.match", pattern=type.pattern)
        else:
            accept, expected = type.__contains__, lambda t: t("expected.one_of", values=", ".join(type))

        def parse(text: str) -> str:
            """Check a value.

            Args:
                text: text entered by the user.
            """
            if accept(text):
                return text
            raise ExpectedError(expected)

        return Type(parse)

    def _parse_params(self, source: str, type: TypeInit | None = None) -> list[Param]:
        """Parse the parameters of a declaration, such as `<a:number> [...rest]`.

        Args:
            source: text of the declaration.
            type: type used instead of those in the declaration.
        """
        # Parameters found so far.
        params = []
        for match in _BRACKETS.finditer(source):
            # Text within the brackets, and whether it accepts several values.
            text = match[1] or match[2]
            variadic = text.startswith("...")
            # Name and type.
            name, _, type_name = text.removeprefix("...").partition(":")
            params.append(Param(name, self._parse_type(type or type_name or "string"), variadic, match[1] is not None))
        return params

    def command(
        self,
        source: str,
        description: str | Text = "",
        *,
        unknown_negative: str = "string",
        unknown_option: str = "error",
        hidden: bool = False,
    ) -> Command:
        """Register a command until the calling component unloads.

        Args:
            source: name followed by the arguments, such as `copy <from> [...to]`.
                A dot precedes the name of a subcommand: `parent.child`. An empty
                name declares the root command.
            description: summary shown in the help.
            unknown_negative: `option` if `-1` is an option rather than a number.
            unknown_option: `allow` to accept unknown options.
            hidden: whether to omit the command in the help.
        """
        # Name of the command.
        name = re.split(r"(?=[\s<\[])", source, maxsplit=1)[0]
        # Declared arguments.
        arguments = self._parse_params(source[len(name) :])
        # Behavior of the command.
        config = CommandConfig(unknown_negative, unknown_option, hidden)
        return Command(unwrap(self), self.ctx, hyphenate(name), arguments, description, config)

    # ----------------------------------------------------------------------
    # Execution
    # ----------------------------------------------------------------------

    async def execute(self, input: Input) -> Any:
        """Execute a command and return the result of its action.

        A mistake of the user raises a `CliSyntaxError`.

        Args:
            input: tokens, starting with the name of the command.
        """
        # Result of a listener, such as the help.
        intercepted = self._events.bail("execute", input)
        if intercepted is not None:
            return intercepted
        # Command found so far, starting with the root command, and the name that was used.
        command, alias = self._aliases.get(""), ""
        while not input.is_empty():
            # Token that may be the name of a subcommand.
            token = input.next()
            # Full name of the subcommand.
            name = f"{command.name}.{token.content}" if command and command.name else token.content
            if name not in self._aliases:
                input.unshift(token)
                break
            command, alias = self._aliases[name], name
        if command is None:
            if input.is_empty():
                raise CliSyntaxError(self.t("error.no_command"))
            raise CliSyntaxError(self.t("error.command_not_found", name=input.next().content))
        # Arguments and options set by the alias.
        preset = command._aliases[alias]
        try:
            return await command.execute(command.parse(input, preset.args, preset.options))
        except CliSyntaxError as error:
            error.command = error.command or command.name
            if error.excess is not None and help.get_subcommands(self, command.name, show_hidden=True):
                # Probably a misspelled subcommand.
                error.args = (self.t("error.unknown_command", name=error.excess),)
            raise

    async def execute_argv(self, argv: Sequence[str] | None = None) -> None:
        """Execute the arguments of the process, and print the result.

        An error is printed to the standard error, and raises `SystemExit(1)`.

        Args:
            argv: arguments to use instead of those of the process.
        """
        try:
            # Result of the action.
            output = await self.execute(Input.Argv(argv))
        except CliSyntaxError as error:
            # Text of the error without the hints of the listeners.
            message = f"{style(self.t("error.prefix"), '1;31', sys.stderr)} {error}"
            print(self._events.cascade("error", error.command, lambda: message), file=sys.stderr)
        except Exception as error:
            traceback.print_exception(error)
        else:
            if output is not None:
                print(output)
            return
        raise SystemExit(1)


EventEmitter.mixin(Cli, "_events", ["on"])
