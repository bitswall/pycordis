"""Ported from upstream `effect.spec.ts`."""

import asyncio

import pytest
from pycordis import Context, FiberState, SuppressedError
from utils import Recorder, capture_errors, sleep


async def test_dispose_by_component_and_manually():
    """An effect is reverted once, by its disposer or by its fiber."""
    root = Context()
    dispose = Recorder()
    fiber = root.use(lambda ctx: ctx.effect(lambda: dispose) and None)
    await fiber
    await fiber.dispose()
    assert len(dispose.calls) == 1
    manual = root.effect(lambda: dispose)
    manual()
    manual()
    assert len(dispose.calls) == 2


async def test_sync_dispose_result_can_be_awaited():
    """`await dispose()` works for every kind of effect."""
    root = Context()
    await root.effect(lambda: lambda: None)()
    await root.effect(lambda: None)()


async def test_yield_dispose_in_reverse_order():
    """Yielded disposers, and the returned one, run in LIFO order."""
    root = Context()
    seq = []

    def setup():
        """Yield two disposers and return a third one."""
        yield lambda: seq.append(1)
        yield lambda: seq.append(2)
        return lambda: seq.append(3)

    dispose = root.effect(setup)
    assert seq == []
    dispose()
    assert seq == [3, 2, 1]


async def test_async_return():
    """The awaited value of an async effect is its disposer."""
    root = Context()
    seq = []

    async def setup():
        """Return a disposer after some asynchronous work."""
        seq.append("start")
        await sleep()
        seq.append("ready")
        return lambda: seq.append("dispose")

    effect = root.effect(setup)
    # the synchronous part of the setup runs immediately
    assert seq == ["start"]
    dispose = await effect
    assert seq == ["start", "ready"]
    await dispose()
    assert seq == ["start", "ready", "dispose"]


async def test_async_yield_aborted():
    """Disposal during setup stops the generator, closes it, and reverts what was done."""
    root = Context()
    seq = []

    async def setup():
        """Yield disposers until the effect is disposed, then record the closing."""
        try:
            yield lambda: seq.append("dispose 1")
            await sleep()
            yield lambda: seq.append("dispose 2")
            seq.append("unreachable")
            yield lambda: seq.append("dispose 3")
        finally:
            seq.append("finally")

    dispose = root.effect(setup)
    await asyncio.sleep(0)
    await dispose()
    assert "unreachable" not in seq
    assert seq == ["finally", "dispose 2", "dispose 1"]


async def test_unload_waits_for_a_teardown_in_progress():
    """All callers share one teardown."""
    root = Context()
    gate = asyncio.Event()
    calls = Recorder(gate.wait)
    holder = []
    fiber = root.use(lambda ctx: holder.append(ctx.effect(lambda: calls)))
    await fiber
    first = holder[0]()
    second = holder[0]()
    unloading = asyncio.ensure_future(fiber.dispose())
    await sleep()
    assert not unloading.done()
    gate.set()
    await asyncio.gather(first, second, unloading)
    assert len(calls.calls) == 1


async def test_failing_setup_rolls_back():
    """Collected disposers run when the setup raises."""
    root = Context()
    seq = []

    def setup():
        """Fail after yielding a disposer."""
        yield lambda: seq.append("rollback")
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        root.effect(setup)
    assert seq == ["rollback"]
    assert root.fiber.get_effects() == []


async def test_failing_async_setup_rolls_back():
    """Awaiting the effect raises, and its fiber waits for the rollback."""
    root = Context()
    seq = []

    async def setup():
        """Fail asynchronously after yielding a disposer."""
        yield lambda: seq.append("rollback")
        await sleep()
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        await root.effect(setup)
    await sleep()
    assert seq == ["rollback"]


async def test_unload_waits_for_async_rollback_of_a_sync_effect():
    """The rollback of a failed setup is part of the unload."""
    root = Context()
    capture_errors(root)
    gate = asyncio.Event()

    def setup():
        """Fail after yielding a disposer that waits for the gate."""
        yield gate.wait
        raise ValueError("boom")

    fiber = root.use(lambda ctx: ctx.effect(setup) and None)
    await sleep()
    assert fiber.state is FiberState.UNLOADING
    gate.set()
    with pytest.raises(ValueError, match="boom"):
        await fiber


async def test_drain_continues_after_errors():
    """Every disposer runs, and the errors are folded."""
    root = Context()
    seq = []
    first, second = ValueError("first"), ValueError("second")

    def fail(error):
        """Raise the given error."""
        raise error

    def setup():
        """Yield two failing disposers after one that works."""
        yield lambda: seq.append("last")
        yield lambda: fail(second)
        yield lambda: fail(first)

    with pytest.raises(SuppressedError) as info:
        root.effect(setup)()
    assert (info.value.error, info.value.suppressed) == (second, first)
    assert seq == ["last"]
    assert root.fiber.get_effects() == []


@pytest.mark.parametrize("value", [1, "text", object()])
async def test_invalid_effect(value):
    """A setup may only return something that yields disposers."""
    with pytest.raises(TypeError, match="Invalid effect"):
        Context().effect(lambda: value)


async def test_component_iterator_is_lifo_and_other_effects_are_concurrent():
    """Yielded effects are drained serially, and registered ones concurrently."""
    root = Context()
    seq = []

    def make(name):
        """Create an effect whose disposal takes time."""
        async def dispose():
            """Record the start and the end of the disposal."""
            seq.append(f"{name} start")
            await sleep()
            seq.append(f"{name} end")

        return lambda: dispose

    def component(ctx):
        """Yield two effects and register another one."""
        yield ctx.effect(make("a"))
        yield ctx.effect(make("b"))
        ctx.effect(make("c"))

    fiber = root.use(component)
    await fiber
    await fiber.dispose()
    assert seq.index("b end") < seq.index("a start")
    assert seq.index("c start") < seq.index("b end")


async def test_leak_and_effect_metadata():
    """A leaked effect is not reverted by its fiber; labels describe the tree."""
    root = Context()
    dispose = Recorder()
    holder = []
    fiber = root.use(lambda ctx: holder.append(ctx.effect(lambda: dispose, "custom")))
    await fiber
    assert [item.label for item in fiber.get_effects()] == ["custom"]
    root.fiber.leak(holder[0])
    assert len(fiber.get_effects()) == 1
    fiber.leak(holder[0])
    await fiber.dispose()
    assert dispose.calls == []
