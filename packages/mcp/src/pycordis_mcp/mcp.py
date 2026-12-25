"""The service `std:mcp`, which decides what AI programs may use."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pycordis import Context, EventEmitter, Result, Service
from pycordis_i18n import Pack
from pycordis_tools import Call, InvalidValue, Tool, ToolError, Tools, describe_function

# Texts of this package.
TEXTS = Pack(__file__)
# Longest text of an answer, in characters.
MAX_LENGTH = 100_000


class McpError(Exception):
    """An application that cannot be connected."""


@dataclass(frozen=True)
class Answer:
    """What an AI program is told after a call."""

    # Result or message.
    text: str
    # Whether the call failed.
    is_error: bool = False


def _call_result(id: str) -> None:
    """Wait for a call that continues in the background, and return its result, or its state if it is still running.

    Args:
        id: identifier of the call.
    """


def _call_cancel(id: str) -> None:
    """Stop a call that continues in the background.

    Args:
        id: identifier of the call.
    """


# Tools of the service itself, which are only descriptions; `Mcp.call()` does their work.
_OWN = {
    name: Tool(name, function, read_only, None, False, False, describe_function(function))
    for name, function, read_only in (("call_cancel", _call_cancel, False), ("call_result", _call_result, True))
}


def _check_http(value: Any) -> list[dict[str, Any]]:
    """Return the mistakes in the option `http`. No message contains the key.

    Args:
        value: raw value.
    """
    if value is None:
        return []
    if not isinstance(value, dict):
        return [{"message": "http must be a map with port and key", "path": ("http",)}]
    # Unknown options, such as another address, which would let other computers connect.
    issues = [{"message": f'unknown key "{key}"', "path": ("http", key)} for key in value if key not in ("port", "key")]
    # Number of the port.
    port = value.get("port")
    if type(port) is not int or not 1 <= port <= 65535:
        issues.append({"message": "port must be a number from 1 to 65535", "path": ("http", "port")})
    if not isinstance(value.get("key"), str | None):
        issues.append({"message": "key must be a text", "path": ("http", "key")})
    return issues


class McpSchema:
    """Validator of the options of `Mcp`."""

    @staticmethod
    def validate(value: Any) -> Result:
        """Validate the options and add the defaults.

        Args:
            value: raw options, all of which may be omitted.
        """
        if value is not None and not isinstance(value, dict):
            return Result(issues=[{"message": "expect a map of options", "path": ()}])
        # Options with their defaults.
        options = {"allow": [], "deny": [], "http": None}
        options.update((key, item) for key, item in (value or {}).items() if item is not None)
        # Problems found so far.
        issues = []
        for key, item in options.items():
            if key == "http":
                issues += _check_http(item)
            elif key not in ("allow", "deny"):
                issues.append({"message": f'unknown key "{key}"', "path": (key,)})
            elif not isinstance(item, list) or not all(isinstance(name, str) for name in item):
                issues.append({"message": f"{key} must be a list of names", "path": (key,)})
        if issues:
            return Result(issues=issues)
        if options["http"] is not None:
            options["http"] = {"key": None, **options["http"]}
        return Result(options)


class Mcp(Service):
    """Offers the tools of `std:tools` to AI programs, as the service `std:mcp`.

    Options:

    - `allow`: names of tools that may change something, none by default;
    - `deny`: names of tools that are never offered, even if they are read-only;
    - `http`: `port` and `key` for connections to the running application, off by default.

    The event `change` is emitted when the offered tools may have changed.
    """

    # Services used by the methods.
    inject = ["std:tools"]
    # Validator of the options.
    Config = McpSchema

    def __init__(self, ctx: Context, config: dict[str, Any]) -> None:
        """Provide the service.

        Args:
            ctx: context of the component.
            config: options, see the class.
        """
        super().__init__(ctx, "std:mcp")
        self.config = config
        # Returns the texts of this package.
        self.t = TEXTS.bind(ctx)
        # Listeners of `change`.
        self._events = EventEmitter(ctx, label="ctx.std.mcp")
        ctx.std.tools.on("change", lambda: self._events.emit("change"))
        if config.get("http") is not None:
            # Imported here, since most applications do not need a web server.
            from . import stdio
            from .http import HttpConnections

            # An application that an AI program has started leaves the port to the one that runs by itself.
            if not stdio.is_reserved:
                ctx.use(HttpConnections, config["http"])

    def _is_allowed(self, tool: Tool) -> bool:
        """Return whether AI programs may use a tool.

        Args:
            tool: tool of `std:tools`.
        """
        return tool.name not in self.config["deny"] and (tool.read_only or tool.name in self.config["allow"])

    def list(self) -> list[Tool]:
        """Return the tools that AI programs may use, sorted by name."""
        # Tools of the application.
        tools = [tool for tool in self.ctx.std.tools.list() if self._is_allowed(tool) and tool.name not in _OWN]
        if any(tool.background for tool in tools):
            tools = sorted([*tools, *_OWN.values()], key=lambda tool: tool.name)
        return tools

    async def call(self, name: str, values: Any = None, *, on_progress: Callable[[Call], Any] | None = None) -> Answer:
        """Call a tool for an AI program.

        Args:
            name: name of the tool.
            values: map of the values for its parameters.
            on_progress: function called with the `Call`, see `Tools.call()`.
        """
        # Service that calls the tools.
        tools = self.ctx.std.tools
        try:
            if name in _OWN:
                # Identifier of the call; whoever knows it has started the call.
                id = _OWN[name].signature.convert({} if values is None else values)["id"]
                # State of the call.
                call = await (tools.cancel(id) if name == "call_cancel" else tools.wait(id, on_progress=on_progress))
            else:
                # The tool, which may be unknown.
                tool = tools.get(name)
                if name in self.config["deny"]:
                    return Answer(self.t("denied", name=name), True)
                if not self._is_allowed(tool):
                    return Answer(self.t("not_allowed", name=name), True)
                call = await tools.call(name, values, on_progress=on_progress)
        except InvalidValue as error:
            return Answer(self.t("invalid", name=name, problem=error), True)
        except ToolError as error:
            return Answer(str(error), True)
        if call.state == "running":
            return Answer(self.t("running", line=tools.describe(call), id=call.id))
        if call.state == "done":
            return Answer(self._write(call.result))
        # An intended cancellation is no error.
        return Answer(call.error or tools.describe(call), name != "call_cancel")

    def _write(self, result: Any) -> str:
        """Write the result of a tool as a text of limited length.

        Args:
            result: text, or a value that can be written as JSON.
        """
        if result is None:
            return self.t("no_result")
        # The complete text.
        text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        if len(text) <= MAX_LENGTH:
            return text
        return f"{text[:MAX_LENGTH]}\n{self.t("cut", shown=MAX_LENGTH, length=len(text))}"


EventEmitter.mixin(Mcp, "_events", ["on"])


async def prepare(ctx: Context) -> None:
    """Add `std:tools` and `std:mcp` to an application whose config file does not contain them.

    Args:
        ctx: root context of the application, which has been loaded.

    Raises:
        McpError: if the config file contains them, but with a mistake. The defaults
            must not replace them, since they could allow more than the user wants.
    """
    for component, module, name in ((Tools, "pycordis_tools", "std:tools"), (Mcp, "pycordis_mcp", "std:mcp")):
        # Record of the component, if the application uses it.
        runtime = ctx[Context.components].get(component)
        # Its instances.
        fibers = list(runtime.fibers) if runtime is not None else []
        for fiber in fibers:
            await fiber.settle()
        if ctx.get(name) is not None:
            continue
        if fibers:
            # Returns the texts of this package.
            t = TEXTS.bind(ctx)
            raise McpError(t("broken_entry", name=module))
        await ctx.use(component)
