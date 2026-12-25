"""Timers that belong to a component, ported from upstream `packages/timer/src/index.ts`."""

from __future__ import annotations

import asyncio  # event loop and futures
import functools  # binds the arguments of a callback
import math  # finds the next tick
from collections.abc import Callable
from typing import Any, overload

from pycordis import Context, FiberError, Service
from pycordis.utils import reject_future, resolve_future


def _next_tick(elapsed: float, delay: float, previous: int) -> int:
    """Return the number of the next tick of an interval, skipping those that were missed.

    Counting ticks, rather than adding delays, keeps the interval from drifting.

    Args:
        elapsed: seconds since the start of the interval.
        delay: seconds between two ticks.
        previous: number of the latest tick that is already taken.
    """
    return max(previous + 1, math.ceil(elapsed / delay))


class Interval:
    """An asynchronous iterator that yields at each tick.

    A tick that nobody waits for is dropped. A timer only runs during a read, so
    leaving an `async for` loop needs no cleanup.
    """

    def __init__(self, ctx: Context, delay: float) -> None:
        """Create an iterator; use `ctx.interval(delay)` instead.

        Args:
            ctx: context that owns the timers.
            delay: seconds between two ticks.
        """
        self._ctx = ctx
        self._delay = delay
        # Event loop, whose clock is not affected by changes of the system time.
        self._loop = asyncio.get_running_loop()
        # Time from which the ticks are counted.
        self._start = self._loop.time()
        # Number of the latest tick that was delivered.
        self._delivered = 0
        # Number of the tick for which each read is waiting. The result is whether the iteration continues.
        self._reads: dict[asyncio.Future[bool], int] = {}
        # Whether the iterator has been closed.
        self._closed = False

    def __aiter__(self) -> Interval:
        """Return the iterator itself."""
        return self

    async def __anext__(self) -> None:
        """Wait for the next tick that no other read is waiting for."""
        if self._closed:
            raise StopAsyncIteration
        # Settled by the tick, by `aclose()`, or by the disposal of the context.
        future: asyncio.Future[bool] = self._loop.create_future()
        # Number of the tick to wait for.
        tick = _next_tick(self._loop.time() - self._start, self._delay, max(self._reads.values(), default=self._delivered))

        def fire() -> None:
            """Deliver the tick."""
            self._delivered = max(self._delivered, tick)
            resolve_future(future, True)

        def setup() -> Callable[[], None]:
            """Start the timer and return its inverse."""
            # Handle of the timer.
            timer = self._loop.call_at(self._start + tick * self._delay, fire)

            def cancel() -> None:
                """Stop the timer, and fail the read if it is still waiting."""
                timer.cancel()
                reject_future(future, FiberError("DISPOSED"))

            return cancel

        # Stops the timer.
        dispose = self._ctx.effect(setup, "ctx.interval()")
        self._reads[future] = tick
        try:
            if not await future:
                raise StopAsyncIteration
        finally:
            del self._reads[future]
            # A cancelled read has a cancelled future, which is not failed again.
            dispose()

    async def aclose(self) -> None:
        """End the iteration, including the reads that are waiting."""
        self._closed = True
        for future in self._reads:
            resolve_future(future, False)


class Scheduled:
    """A function whose calls are delayed or dropped, created by `throttle()` and `debounce()`."""

    def __init__(
        self,
        ctx: Context,
        label: str,
        trigger: Callable[[Callable[..., Any], Callable[[], Any]], asyncio.TimerHandle | None],
        callback: Callable[..., Any],
    ) -> None:
        """Create a function that works until it is disposed.

        Args:
            ctx: context that owns the timer.
            label: label of the effect.
            trigger: called with `(now, later)` at each call. `now()` runs the
                callback and passes its error on, while `later()` only reports
                it. The trigger returns the timer that it started, if any.
            callback: the original function, which may be asynchronous.
        """
        self._trigger = trigger
        self._callback = callback
        # Fiber to which errors without a caller are reported.
        self._fiber = ctx.fiber
        # Timer of the pending call.
        self._timer: asyncio.TimerHandle | None = None
        # Whether calls are ignored.
        self._disposed = False
        # Cancels the pending call, and ignores the later ones.
        self.dispose = ctx.effect(lambda: self._dispose, label)

    def _dispose(self) -> None:
        """Implement `dispose()`."""
        self._disposed = True
        self._cancel()

    def _cancel(self) -> None:
        """Cancel the pending call."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def __call__(self, *args: Any, **kwargs: Any) -> None:
        """Request a call with these arguments."""
        if self._disposed:
            return
        self._cancel()
        # The callback with its arguments.
        call = functools.partial(self._callback, *args, **kwargs)

        def now() -> None:
            """Run the callback for the current caller."""
            # Result of the callback, which is awaited if it is asynchronous.
            result = call()
            self._fiber._callback(lambda: result)

        # Timer started by the trigger. A callback that calls this function
        # again may already have started another one, which is kept.
        timer = self._trigger(now, lambda: self._fiber._callback(call))
        if timer is not None:
            self._timer = timer


class TimerService(Service):
    """The service `std:timer`, whose methods are also available as `ctx.timeout()` and so on.

    All delays are in seconds. A timer is cancelled when the component that
    created it unloads. A callback may be asynchronous; its error is reported to
    the component registry.
    """

    def __init__(self, ctx: Context) -> None:
        """Provide the service.

        Args:
            ctx: context of the component.
        """
        super().__init__(ctx, "std:timer")
        ctx[Context.services].mixin("std:timer", ["timeout", "interval", "throttle", "debounce"])

    @overload
    def timeout(self, callback: Callable[[], Any], delay: float, /) -> Callable[[], Any]:
        """Run `callback` once after `delay` seconds."""

    @overload
    def timeout(self, delay: float, /) -> asyncio.Future[None]:
        """Return an awaitable that completes after `delay` seconds."""

    def timeout(self, *args: Any) -> Any:
        """Wait once.

        Args:
            args: `(callback, delay)` to run a function, or `(delay)` to await the result.

        Returns:
            a disposer that cancels the timer, or an awaitable, which raises a
            `FiberError` if the component unloads first.
        """
        # Context that owns the timer.
        ctx = self.ctx
        # Event loop that runs the timer.
        loop = asyncio.get_running_loop()
        if len(args) == 2:
            callback, delay = args

            def fire() -> None:
                """Remove the effect, then run the callback."""
                dispose()
                ctx.fiber._callback(callback)

            def setup() -> Callable[[], None]:
                """Start the timer and return its inverse."""
                return loop.call_later(delay, fire).cancel

            # Cancels the timer.
            dispose = ctx.effect(setup, "ctx.timeout()")
            return dispose
        (delay,) = args
        # Awaitable returned to the caller.
        future: asyncio.Future[None] = loop.create_future()

        def setup_future() -> Callable[[], None]:
            """Start the timer and return its inverse."""
            # Handle of the timer.
            timer = loop.call_later(delay, resolve_future, future)

            def cancel() -> None:
                """Stop the timer, and fail the waiter if it is still waiting."""
                timer.cancel()
                reject_future(future, FiberError("DISPOSED"))

            return cancel

        # Removes the effect once the future is settled, or cancelled together with its waiter.
        dispose_future = ctx.effect(setup_future, "ctx.timeout()")

        def finish(future: asyncio.Future[None]) -> None:
            """Remove the effect; an error that nobody awaits is ignored.

            Args:
                future: the settled future.
            """
            dispose_future()
            if not future.cancelled():
                future.exception()

        future.add_done_callback(finish)
        return future

    @overload
    def interval(self, callback: Callable[[], Any], delay: float, /) -> Callable[[], Any]:
        """Run `callback` every `delay` seconds."""

    @overload
    def interval(self, delay: float, /) -> Interval:
        """Return an asynchronous iterator that yields every `delay` seconds."""

    def interval(self, *args: Any) -> Any:
        """Wait repeatedly. Ticks that are missed, because the event loop was busy, are skipped.

        Args:
            args: `(callback, delay)` to run a function, or `(delay)` for use with `async for`.

        Returns:
            a disposer that stops the timer, or an asynchronous iterator, which
            raises a `FiberError` if the component unloads.
        """
        # Context that owns the timer.
        ctx = self.ctx
        # Seconds between two ticks.
        delay = args[-1]
        if delay <= 0:
            raise ValueError("the delay of an interval must be positive")
        if len(args) == 1:
            return Interval(ctx, delay)
        # Function to run.
        callback = args[0]
        # Event loop that runs the timer.
        loop = asyncio.get_running_loop()

        def setup() -> Callable[[], None]:
            """Start the timer and return its inverse."""
            # Time from which the ticks are counted, and the number of the latest one.
            start, tick = loop.time(), 0
            # Handle of the next tick, or `None` once the timer is stopped.
            timer: asyncio.TimerHandle | None = None

            def schedule() -> None:
                """Wait for the next tick."""
                nonlocal tick, timer
                tick = _next_tick(loop.time() - start, delay, tick)
                timer = loop.call_at(start + tick * delay, fire)

            def fire() -> None:
                """Run the callback, which may stop the timer."""
                ctx.fiber._callback(callback)
                if timer is not None:
                    schedule()

            def cancel() -> None:
                """Stop the timer."""
                nonlocal timer
                if timer is not None:
                    timer.cancel()
                    timer = None

            schedule()
            return cancel

        return ctx.effect(setup, "ctx.interval()")

    def throttle(self, callback: Callable[..., Any], delay: float, no_trailing: bool = False) -> Scheduled:
        """Limit how often a function runs.

        Args:
            callback: function to run.
            delay: least number of seconds between two calls.
            no_trailing: whether to drop the calls that come too early, instead
                of running the last one of them at the end of the delay.

        Returns:
            a function that accepts the arguments of `callback`; its `dispose()` cancels it.
        """
        # Event loop that runs the timer.
        loop = asyncio.get_running_loop()
        # Time of the latest call.
        last = -math.inf

        def trigger(now: Callable[..., Any], later: Callable[[], Any]) -> asyncio.TimerHandle | None:
            """Run the callback, or start a timer for it.

            Args:
                now: runs the callback for the caller.
                later: runs the callback from a timer.
            """
            nonlocal last

            def run_later() -> None:
                """Run the callback at the end of the delay."""
                nonlocal last
                last = loop.time()
                later()

            # Seconds until the callback may run again.
            remaining = last + delay - loop.time()
            if remaining > 0:
                return None if no_trailing else loop.call_later(remaining, run_later)
            last = loop.time()
            now()
            return None

        return Scheduled(self.ctx, "ctx.throttle()", trigger, callback)

    def debounce(self, callback: Callable[..., Any], delay: float) -> Scheduled:
        """Delay a function until it has not been called for a while.

        Args:
            callback: function to run.
            delay: number of seconds without a call.

        Returns:
            a function that accepts the arguments of `callback`; its `dispose()` cancels it.
        """
        # Event loop that runs the timer.
        loop = asyncio.get_running_loop()
        return Scheduled(self.ctx, "ctx.debounce()", lambda now, later: loop.call_later(delay, later), callback)
