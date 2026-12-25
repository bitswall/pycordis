"""Helpers ported from upstream `packages/core/tests/utils.ts`."""

import asyncio  # timers and events

from pycordis import Context, EventEmitter, Result, Service

# Name of the event used by the event tests.
event = "custom-event"


async def sleep(seconds=0.005):
    """Let every callback that is ready run, like `setTimeout(resolve, 0)`.

    Turns of the event loop are counted, so that a slow machine does not matter.
    """
    for _ in range(50):
        await asyncio.sleep(0)
    await asyncio.sleep(seconds)


class Schema:
    """A Standard Schema whose behavior is given by a function."""

    def __init__(self, validate):
        """Store `validate`, which returns a `Result` or an awaitable of one."""
        self.validate = validate


def capture_errors(ctx):
    """Collect the errors that the component registry of `ctx` reports."""
    errors = []  # exceptions in the order of being reported
    ctx[Context.components].on("error", lambda fiber, error: errors.append(error))
    return errors


class Recorder:
    """A callable that records its calls, like `mock.fn()`."""

    def __init__(self, implementation=None):
        """Wrap `implementation`, or do nothing when called if it is omitted."""
        self.calls = []
        self.implementation = implementation

    def __call__(self, *args):
        """Record `args` and forward them."""
        self.calls.append(args)
        return self.implementation(*args) if self.implementation else None


class Counter:
    """A traceable object that registers an effect in the accessing context."""

    __cordis_tracker__ = Service.Tracker(property="ctx")

    def __init__(self, ctx):
        """Start counting from zero."""
        self.ctx = ctx
        self.value = 0

    def increase(self):
        """Increase the value until the accessing fiber unloads."""

        def setup():
            """Apply the change and return its inverse."""
            self.value += 1

            def revert():
                """Undo the change."""
                self.value -= 1

            return revert

        return self.ctx.effect(setup)


class EventService(Service):
    """A service hosting events through the methods of an `EventEmitter`."""

    def __init__(self, ctx):
        """Provide the service as `ctx.events`."""
        super().__init__(ctx, "events")
        self._events = EventEmitter(ctx)


EventEmitter.mixin(EventService, "_events", ["on", "once", "emit", "emit_async", "bail", "bail_async", "cascade"])


def ok(value):
    """Build a successful validation result."""
    return Result(value=value)
