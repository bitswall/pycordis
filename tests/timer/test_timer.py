"""Tests of the timers, ported from upstream `packages/timer/tests/index.spec.ts`.

They run on an event loop with a virtual clock, so they neither wait nor depend
on the speed of the machine.
"""

import asyncio
import functools
import inspect
import selectors

import pytest
from pycordis import Component, Context, FiberError
from pycordis_timer import TimerService


class VirtualSelector(selectors.SelectSelector):
    """A selector that advances the virtual clock instead of waiting."""

    # Current time of the loop in seconds.
    now = 0.0

    def select(self, timeout=None):
        """Return the events that are ready, or skip to the next timer."""
        assert timeout is not None, "deadlock: no timer is running"
        self.now += max(timeout, 0)
        return super().select(0)


class VirtualLoop(asyncio.SelectorEventLoop):
    """An event loop with a virtual clock."""

    def __init__(self):
        """Create a loop whose clock starts at zero."""
        self.selector = VirtualSelector()
        super().__init__(self.selector)

    def time(self):
        """Return the virtual time."""
        return self.selector.now


def virtual(function):
    """Run a test with a virtual clock and a context that has timers."""

    @functools.wraps(function)
    def run(**arguments):
        """Run the test."""

        async def main():
            """Create the application."""
            ctx = Context()
            await ctx.use(TimerService)
            await function(ctx, **arguments)

        with asyncio.Runner(loop_factory=VirtualLoop) as runner:
            runner.run(main())

    # hides the parameter `ctx` from pytest
    signature = inspect.signature(function)
    run.__signature__ = signature.replace(parameters=list(signature.parameters.values())[1:])
    return run


def recorder():
    """Return a function that records the virtual time of its calls, and these times."""
    times = []

    def callback(*args):
        """Record the current time, rounded to the precision of the tests."""
        times.append(round(asyncio.get_running_loop().time(), 3))

    return callback, times


async def use(ctx, apply):
    """Run a component that requires the timers, and return its fiber."""
    fiber = ctx.use(Component.define(apply, inject=["std:timer"]))
    await fiber
    return fiber


# --------------------------------------------------------------------------
# timeout
# --------------------------------------------------------------------------


@virtual
async def test_timeout(ctx):
    """The callback runs once."""
    callback, times = recorder()
    ctx.timeout(callback, 1)
    assert [effect.label for effect in ctx.fiber.get_effects()][-1:] == ["ctx.timeout()"]
    await asyncio.sleep(3)
    assert times == [1]
    assert "ctx.timeout()" not in [effect.label for effect in ctx.fiber.get_effects()]


@virtual
async def test_timeout_dispose(ctx):
    """The disposer cancels the timer."""
    callback, times = recorder()
    ctx.timeout(callback, 1)()
    await asyncio.sleep(3)
    assert times == []


@virtual
async def test_timeout_belongs_to_the_caller(ctx):
    """The timer is cancelled when the component unloads."""
    callback, times = recorder()
    fiber = await use(ctx, lambda ctx: ctx.timeout(callback, 1) and None)
    await fiber.dispose()
    await asyncio.sleep(3)
    assert times == []


@virtual
async def test_timeout_awaitable(ctx):
    """Without a callback, the timer is awaited."""
    start = asyncio.get_running_loop().time()
    await ctx.timeout(1)
    assert asyncio.get_running_loop().time() - start == pytest.approx(1)
    assert "ctx.timeout()" not in [effect.label for effect in ctx.fiber.get_effects()]


@virtual
async def test_timeout_awaitable_rejects_on_dispose(ctx):
    """The waiter receives an error if the component unloads first."""
    pending = []
    fiber = await use(ctx, lambda ctx: pending.append(ctx.timeout(1)))
    waiter = asyncio.ensure_future(pending[0])
    await asyncio.sleep(0.5)
    await fiber.dispose()
    with pytest.raises(FiberError) as info:
        await waiter
    assert info.value.code == "DISPOSED"


@virtual
async def test_timeout_cancelled_waiter(ctx):
    """A cancelled waiter leaves no timer behind."""
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.5):
            await ctx.timeout(1)
    await asyncio.sleep(0)
    assert "ctx.timeout()" not in [effect.label for effect in ctx.fiber.get_effects()]


@virtual
async def test_failing_callbacks_are_reported(ctx):
    """An error of a callback has no caller, so it is reported; an asynchronous one as well."""
    errors = []
    ctx[Context.components].on("error", lambda fiber, error: errors.append(str(error)))

    def fail():
        """Raise at once."""
        raise ValueError("sync")

    async def fail_later():
        """Raise after a while."""
        await asyncio.sleep(0.1)
        raise ValueError("async")

    ctx.timeout(fail, 1)
    ctx.timeout(fail_later, 2)
    dispose = ctx.interval(fail, 5)
    await asyncio.sleep(11)
    dispose()
    assert errors == ["sync", "async", "sync", "sync"]


# --------------------------------------------------------------------------
# interval
# --------------------------------------------------------------------------


@virtual
async def test_interval(ctx):
    """The callback runs repeatedly, without accumulating delays."""
    callback, times = recorder()
    dispose = ctx.interval(callback, 0.1)
    await asyncio.sleep(0.55)
    dispose()
    await asyncio.sleep(1)
    assert times == [0.1, 0.2, 0.3, 0.4, 0.5]


@virtual
async def test_interval_skips_missed_ticks(ctx):
    """Ticks missed while the event loop was blocked are not repeated."""
    callback, times = recorder()

    def slow():
        """Block the event loop during the first call."""
        callback()
        if len(times) == 1:
            asyncio.get_running_loop().selector.now += 3.5

    dispose = ctx.interval(slow, 1)
    await asyncio.sleep(6.2)
    dispose()
    assert times == [1, 5, 6]


@virtual
async def test_interval_dispose_within_callback(ctx):
    """The callback may stop its own timer."""
    times = []

    def callback():
        """Stop at the second call."""
        times.append(1)
        if len(times) == 2:
            dispose()

    dispose = ctx.interval(callback, 1)
    await asyncio.sleep(5)
    assert len(times) == 2


@pytest.mark.parametrize("delay", [0, -1])
@virtual
async def test_interval_requires_a_positive_delay(ctx, delay):
    """An interval without delay would block the event loop."""
    with pytest.raises(ValueError, match="positive"):
        ctx.interval(delay)
    with pytest.raises(ValueError, match="positive"):
        ctx.interval(lambda: None, delay)


@virtual
async def test_iterator(ctx):
    """Without a callback, an interval is iterated; leaving the loop stops the timer."""
    callback, times = recorder()
    async for _ in ctx.interval(1):
        callback()
        if len(times) == 3:
            break
    assert times == [1, 2, 3]
    assert "ctx.interval()" not in [effect.label for effect in ctx.fiber.get_effects()]


@virtual
async def test_iterator_skips_ticks_that_nobody_awaits(ctx):
    """A slow body does not queue up ticks."""
    callback, times = recorder()
    async for _ in ctx.interval(1):
        callback()
        if len(times) == 3:
            break
        await asyncio.sleep(1.5)
    assert times == [1, 3, 5]


@virtual
async def test_iterator_concurrent_reads(ctx):
    """Each tick completes one read."""
    callback, times = recorder()
    iterator = ctx.interval(1)
    for _ in range(3):
        asyncio.ensure_future(anext(iterator)).add_done_callback(callback)
    await asyncio.sleep(5)
    assert times == [1, 2, 3]


@virtual
async def test_iterator_close(ctx):
    """Closing the iterator ends all reads."""
    iterator = ctx.interval(1)
    reads = [asyncio.ensure_future(anext(iterator, "end")) for _ in range(3)]
    await asyncio.sleep(0.5)
    await iterator.aclose()
    assert await asyncio.gather(*reads) == ["end"] * 3
    assert await anext(iterator, "end") == "end"


@virtual
async def test_iterator_rejects_on_dispose(ctx):
    """All reads fail if the component unloads, and later ones too."""
    iterators = []
    fiber = await use(ctx, lambda ctx: iterators.append(ctx.interval(1)))
    reads = [asyncio.ensure_future(anext(iterators[0])) for _ in range(3)]
    await asyncio.sleep(0.5)
    await fiber.dispose()
    results = await asyncio.gather(*reads, return_exceptions=True)
    assert [getattr(result, "code", None) for result in results] == ["DISPOSED"] * 3
    with pytest.raises(FiberError):
        await anext(iterators[0])


# --------------------------------------------------------------------------
# throttle
# --------------------------------------------------------------------------


@virtual
async def test_throttle(ctx):
    """Calls are at least `delay` apart, and the last one is not lost."""
    callback, times = recorder()
    throttled = ctx.throttle(callback, 1)
    throttled()
    await asyncio.sleep(0.6)
    throttled()
    await asyncio.sleep(0.6)
    throttled()
    await asyncio.sleep(2)
    assert times == [0, 1, 2]


@virtual
async def test_throttle_uses_the_latest_arguments(ctx):
    """The trailing call receives the arguments of the last invocation."""
    calls = []
    throttled = ctx.throttle(lambda *args, **kwargs: calls.append((args, kwargs)), 1)
    throttled(1)
    throttled(2)
    throttled(3, key=4)
    await asyncio.sleep(3)
    assert calls == [((1,), {}), ((3,), {"key": 4})]


@virtual
async def test_throttle_no_trailing(ctx):
    """Calls within the delay are dropped."""
    callback, times = recorder()
    throttled = ctx.throttle(callback, 1, no_trailing=True)
    throttled()
    await asyncio.sleep(0.5)
    throttled()
    await asyncio.sleep(2)
    throttled()
    assert times == [0, 2.5]


@pytest.mark.parametrize("no_trailing", [True, False])
@virtual
async def test_throttle_disposed(ctx, no_trailing):
    """A disposed function does nothing."""
    callback, times = recorder()
    throttled = ctx.throttle(callback, 1, no_trailing)
    throttled.dispose()
    throttled()
    await asyncio.sleep(2)
    throttled()
    assert times == []


@virtual
async def test_throttle_in_unloaded_component(ctx):
    """The trailing call is cancelled, and later invocations are ignored."""
    callback, times = recorder()
    functions = []
    fiber = await use(ctx, lambda ctx: functions.append(ctx.throttle(callback, 1)))
    functions[0]()
    functions[0]()
    await fiber.dispose()
    await asyncio.sleep(2)
    functions[0]()
    assert times == [0]


@virtual
async def test_throttle_reentrant(ctx):
    """A call made by the callback itself is cancelled on unload."""
    callback, times = recorder()
    functions = []

    def apply(ctx):
        """Create a function that calls itself."""

        def run():
            """Record the call, and call the throttled function again."""
            callback()
            functions[0]()

        functions.append(ctx.throttle(run, 1))

    fiber = await use(ctx, apply)
    functions[0]()
    await fiber.dispose()
    await asyncio.sleep(3)
    assert times == [0]


# --------------------------------------------------------------------------
# debounce
# --------------------------------------------------------------------------


@virtual
async def test_debounce(ctx):
    """Only the last of several calls runs."""
    callback, times = recorder()
    debounced = ctx.debounce(callback, 1)
    for _ in range(3):
        debounced()
        await asyncio.sleep(0.4)
    await asyncio.sleep(2)
    assert times == [1.8]


@virtual
async def test_debounce_disposed(ctx):
    """A pending call is cancelled by the disposer, and by unloading."""
    callback, times = recorder()
    debounced = ctx.debounce(callback, 1)
    debounced()
    debounced.dispose()
    debounced()
    functions = []
    fiber = await use(ctx, lambda ctx: functions.append(ctx.debounce(callback, 1)))
    functions[0]()
    await fiber.dispose()
    functions[0]()
    await asyncio.sleep(3)
    assert times == []


@virtual
async def test_async_callback_of_scheduled_function(ctx):
    """A coroutine function may be throttled or debounced."""
    callback, times = recorder()

    async def run():
        """Record the time after a while."""
        await asyncio.sleep(0.1)
        callback()

    ctx.throttle(run, 1)()
    ctx.debounce(run, 1)()
    await asyncio.sleep(3)
    assert times == [0.1, 1.1]
