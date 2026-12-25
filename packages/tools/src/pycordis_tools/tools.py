"""The service `std:tools`."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pycordis import Context, EventEmitter, Result, Service
from pycordis.utils import is_pending
from pycordis_i18n import Pack

from .call import Call, Run, ToolError, current, logger
from .schema import InvalidValue, Signature, describe_function, to_plain

# Texts of this package.
TEXTS = Pack(__file__)
# Names that all AI programs accept.
_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
# Seconds within which every call is answered, which no option can raise.
MAX_TIMEOUT = 15


def _is_positive(value: Any, maximum: float) -> bool:
    """Return whether `value` is a number above 0 and not above `maximum`."""
    return type(value) in (int, float) and 0 < value <= maximum


@dataclass(frozen=True)
class Tool:
    """A function that programs outside the application may call by its name."""

    # Unique name.
    name: str
    # The function itself.
    function: Callable[..., Any]
    # Whether the author states that the tool changes nothing.
    read_only: bool
    # Seconds after which the caller gets an answer, or `None` for the limit of the service.
    timeout: float | None
    # Whether the function runs in a thread.
    thread: bool
    # Whether the function continues after the time limit.
    background: bool
    # Parameters and docstring of the function.
    signature: Signature = field(repr=False)
    # Description that replaces the docstring; it may be a text that follows the language.
    text: Any = field(default=None, repr=False)
    # Unfinished work of this tool.
    runs: set[Run] = field(default_factory=set, repr=False, compare=False)

    @property
    def description(self) -> str:
        """What the tool does."""
        return self.signature.description if self.text is None else str(self.text)

    @property
    def schema(self) -> dict[str, Any]:
        """JSON Schema of the values."""
        return self.signature.schema


class ToolsSchema:
    """Validator of the options of `Tools`."""

    # Defaults of the options.
    defaults = {"timeout": MAX_TIMEOUT, "interval": 1, "history": 20}
    # Description and type of each option.
    fields = {
        "timeout": (f"a number of seconds above 0, at most {MAX_TIMEOUT}", lambda value: _is_positive(value, MAX_TIMEOUT)),
        "interval": ("a positive number", lambda value: _is_positive(value, float("inf"))),
        "history": ("a positive integer", lambda value: type(value) is int and value > 0),
    }

    @staticmethod
    def validate(value: Any) -> Result:
        """Validate the options and add the defaults.

        Args:
            value: raw options, all of which may be omitted.
        """
        if value is not None and not isinstance(value, dict):
            return Result(issues=[{"message": "expect a map of options", "path": ()}])
        # Options that are given.
        options = {key: item for key, item in (value or {}).items() if item is not None}
        # Problems found so far.
        issues = []
        for key, item in options.items():
            if key not in ToolsSchema.fields:
                issues.append({"message": f'unknown key "{key}"', "path": (key,)})
            elif not ToolsSchema.fields[key][1](item):
                issues.append({"message": f"{key} must be {ToolsSchema.fields[key][0]}", "path": (key,)})
        return Result(issues=issues) if issues else Result({**ToolsSchema.defaults, **options})


class Tools(Service):
    """Registers tools and calls them, as the service `std:tools`.

    Options:

    - `timeout`: seconds within which a call is answered, 15 by default, which is also the maximum;
    - `interval`: seconds between two messages about the progress, 1 by default;
    - `history`: number of finished background calls whose results are kept, 20 by default.

    The event `change` is emitted when a tool is added or removed.
    """

    # Validator of the options.
    Config = ToolsSchema

    def __init__(self, ctx: Context, config: dict[str, Any]) -> None:
        """Provide the service.

        Args:
            ctx: context of the component.
            config: options, see the class.
        """
        super().__init__(ctx, "std:tools")
        self.config = config
        # Returns the texts of this package.
        self.t = TEXTS.bind(ctx)
        # Listeners of `change`.
        self._events = EventEmitter(ctx, label="ctx.std.tools")
        # Tools by name.
        self._tools: dict[str, Tool] = {}
        # Work that is running, or whose result is kept, by identifier.
        self._runs: dict[str, Run] = {}

    # ----------------------------------------------------------------------
    # Tools
    # ----------------------------------------------------------------------

    def tool(
        self,
        function: Callable[..., Any] | None = None,
        *,
        name: str | None = None,
        description: Any = None,
        read_only: bool = False,
        timeout: float | None = None,
        thread: bool = False,
        background: bool = False,
    ) -> Any:
        """Offer a function as a tool until the calling component unloads. Use it as a decorator.

        Args:
            function: function to offer, which stays usable as it is.
            name: unique name, by default that of the function.
            description: what the tool does, by default the docstring.
            read_only: whether the tool changes nothing. An AI may use other tools only with permission.
            timeout: seconds after which the caller gets an answer, if this is less than the limit of the service.
            thread: whether to run the function in a thread, for a normal function that takes long.
            background: whether the work continues when the time is over, instead of being stopped.
        """
        if function is None:
            return lambda function: self.tool(
                function, name=name, description=description, read_only=read_only, timeout=timeout, thread=thread,
                background=background,
            )  # fmt: skip
        if name is None:
            name = function.__name__
        if not _NAME.fullmatch(name):
            raise ValueError(f'name "{name}" must have 1 to 64 lower case letters, digits and "_", and start with a letter')
        if timeout is not None and not _is_positive(timeout, MAX_TIMEOUT):
            raise ValueError(f'timeout of tool "{name}" must be a number of seconds above 0, at most {MAX_TIMEOUT}')
        # The tool with everything that is known about its function.
        tool = Tool(name, function, read_only, timeout, thread, background, describe_function(function), description)
        if description is None and not tool.description:
            raise ValueError(f'tool "{name}" needs a description or a docstring')

        def setup() -> Callable[[], Any]:
            """Add the tool, and return the inverse."""
            if name in self._tools:
                raise ValueError(f'tool "{name}" is already registered')
            self._tools[name] = tool
            self._emit_change()

            async def remove() -> None:
                """Remove the tool, and wait until its work has stopped."""
                del self._tools[name]
                self._emit_change()
                # Work that needs the component.
                runs = list(tool.runs)
                for run in runs:
                    run.stop()
                if runs:
                    await asyncio.wait([run.task for run in runs], timeout=MAX_TIMEOUT)

            return remove

        self.ctx.effect(setup, f"ctx.std.tools.tool({name})")
        return function

    def _emit_change(self) -> None:
        """Tell the listeners that the tools have changed. Their errors do not affect the owner of the tool."""
        try:
            self._events.emit("change")
        except Exception:
            logger.exception("a listener for changes of the tools failed")

    def list(self) -> list[Tool]:
        """Return all tools, sorted by name."""
        return [self._tools[name] for name in sorted(self._tools)]

    def get(self, name: str) -> Tool:
        """Return a tool, or raise `ToolError`.

        Args:
            name: name of the tool.
        """
        if name not in self._tools:
            raise ToolError(self.t("unknown_tool", name=name))
        return self._tools[name]

    # ----------------------------------------------------------------------
    # Calls
    # ----------------------------------------------------------------------

    async def call(self, name: str, values: Any = None, *, on_progress: Callable[[Call], Any] | None = None) -> Call:
        """Call a tool, and return within the time limit.

        Args:
            name: name of the tool.
            values: map of the values for its parameters.
            on_progress: function called with the `Call` at each report of the tool, and regularly in between.

        Returns:
            the call, whose state is `"done"`, or `"running"` if a background tool continues.

        Raises:
            ToolError: if the call is refused, fails, is cancelled or takes too long.
        """
        # The tool.
        tool = self.get(name)
        try:
            # Arguments of its function.
            arguments = tool.signature.convert({} if values is None else values)
        except InvalidValue as error:
            raise ToolError(self.t("invalid", name=name, problem=error)) from None
        # The work, which has a task of its own, so that it can outlive this method.
        run = Run(name)
        run.task = asyncio.create_task(self._execute(tool, run, arguments))
        self._runs[run.call.id] = run
        tool.runs.add(run)
        run.task.add_done_callback(lambda _: self._settle(tool, run))
        # Seconds until the answer, and the part of them in which stopped work can clean up.
        limit = min(tool.timeout or MAX_TIMEOUT, self.config["timeout"])
        grace = 0 if tool.background else min(0.1, limit / 10)
        try:
            await self._watch(run, limit - grace, on_progress)
            if not run.task.done():
                if tool.background:
                    run.kept = True
                    return run.call
                run.stop()
                await asyncio.wait([run.task], timeout=grace)
                if run.call.state in ("running", "cancelled"):
                    raise ToolError(self.t("timeout", name=name, seconds=f"{limit:g}"))
        except asyncio.CancelledError:
            run.stop()
            await asyncio.wait([run.task], timeout=grace or 0.1)
            raise
        finally:
            if not run.kept:
                self._runs.pop(run.call.id, None)
        if run.call.state == "cancelled":
            raise ToolError(self.t("cancelled", name=name))
        if run.call.state == "failed":
            raise ToolError(run.call.error)
        return run.call

    async def _execute(self, tool: Tool, run: Run, arguments: dict[str, Any]) -> None:
        """Run the function of a tool, and record how it ends.

        Args:
            tool: tool to run.
            run: work to which this task belongs.
            arguments: arguments of the function.
        """
        current.set(run)
        try:
            # Result of the function.
            result = await asyncio.to_thread(tool.function, **arguments) if tool.thread else tool.function(**arguments)
            if is_pending(result):
                result = await result
            try:
                run.finish("done", to_plain(result))
            except (TypeError, RecursionError) as error:
                run.finish("failed", error=self.t("not_json", name=tool.name, problem=error))
        except asyncio.CancelledError:
            run.finish("cancelled")
        except ToolError as error:
            run.finish("failed", error=str(error))
        except Exception as error:
            logger.exception("tool %s failed", tool.name)
            run.finish("failed", error=str(error) or type(error).__name__)

    def _settle(self, tool: Tool, run: Run) -> None:
        """Forget old results after the end of some work, which may have been stopped before its first step.

        Args:
            tool: tool that did the work.
            run: work that has ended.
        """
        if run.call.state == "running":
            run.finish("cancelled")
        tool.runs.discard(run)
        # Work that has ended and whose result is kept, oldest first.
        finished = [item for item in self._runs.values() if item.kept and item.task.done()]
        for item in finished[: -self.config["history"]]:
            del self._runs[item.call.id]

    async def _watch(self, run: Run, seconds: float, on_progress: Callable[[Call], Any] | None) -> None:
        """Wait for the end of some work, and report its progress.

        Args:
            run: work to wait for.
            seconds: longest time to wait.
            on_progress: function called with the `Call`.
        """
        # Time at which the waiting ends.
        deadline = run.loop.time() + seconds
        if on_progress is not None:
            run.listeners.append(on_progress)
        try:
            while not run.task.done() and (remaining := deadline - run.loop.time()) > 0:
                # Time until the next message.
                interval = self.config["interval"]
                await asyncio.wait([run.task], timeout=min(interval, remaining))
                if remaining <= interval:
                    # A coarse clock may show that a tiny rest remains, which is not worth another message.
                    break
                if on_progress is not None and not run.task.done():
                    try:
                        on_progress(run.call)
                    except Exception:
                        logger.exception("a listener for the progress of %s failed", run.call.tool)
        finally:
            if on_progress is not None:
                run.listeners.remove(on_progress)

    def calls(self) -> list[Call]:
        """Return the running calls, and the finished ones whose results are kept, oldest first."""
        return [run.call for run in self._runs.values()]

    def _get_run(self, id: str) -> Run:
        """Return the work of a call, or raise `ToolError`.

        Args:
            id: identifier of the call.
        """
        if id not in self._runs:
            raise ToolError(self.t("unknown_call", id=id))
        return self._runs[id]

    def get_call(self, id: str) -> Call:
        """Return a call, or raise `ToolError`.

        Args:
            id: identifier of the call.
        """
        return self._get_run(id).call

    async def wait(self, id: str, timeout: float | None = None, *, on_progress: Callable[[Call], Any] | None = None) -> Call:
        """Wait for the end of a call, and return it in any state. Leaving earlier does not stop the work.

        Args:
            id: identifier of the call.
            timeout: seconds to wait, at most the limit of the service.
            on_progress: function called with the `Call`, see `call()`.
        """
        # Work of the call.
        run = self._get_run(id)
        # Limit of the service.
        limit = self.config["timeout"]
        await self._watch(run, limit if timeout is None else min(timeout, limit), on_progress)
        return run.call

    async def cancel(self, id: str) -> Call:
        """Stop a call, and return it. Its state stays `"running"` if the tool does not stop in time.

        Args:
            id: identifier of the call.
        """
        # Work of the call.
        run = self._get_run(id)
        run.stop()
        return await self.wait(id)

    def describe(self, call: Call) -> str:
        """Return one line about a call for a person: the tool, the step, the start and the duration.

        Args:
            call: call to describe.
        """
        # Names of the states in the language of the user.
        states = {
            "running": self.t("running"), "done": self.t("done"), "failed": self.t("failed"), "cancelled": self.t("stopped"),
        }  # fmt: skip
        # What the call is doing.
        step = states[call.state]
        if call.state == "running":
            # Percentage, if it is known.
            share = "" if call.progress is None else f"{call.progress:.0%} "
            step = f"{share}{call.message or step}"
        return self.t("line", tool=call.tool, step=step, start=f"{call.started:%H:%M:%S}", seconds=f"{call.elapsed:.0f}")


EventEmitter.mixin(Tools, "_events", ["on"])
