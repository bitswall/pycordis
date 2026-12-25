"""Ported from upstream `events.spec.ts`."""

import asyncio

import pytest
from pycordis import Context, EventEmitter, FiberError, Symbol
from utils import EventService, Recorder, capture_errors, event, sleep


async def setup():
    """Create a root context providing `events`."""
    root = Context()
    await root.use(EventService)
    return root


async def test_on_prepend_and_dispose():
    """Listeners run in order, prepended ones first, until disposed."""
    root = await setup()
    seq = []
    root.events.on(event, lambda: seq.append(1))
    off = root.events.on(event, lambda: seq.append(2), prepend=True)
    root.events.emit(event)
    off()
    root.events.emit(event)
    assert seq == [2, 1, 1]


async def test_symbol_event_names():
    """A symbol is a valid event name."""
    root = await setup()
    name = Symbol("event")
    root.events.on(name, lambda value: value + 1)
    assert root.events.bail(name, 1) == 2
    assert await root.events.bail_async(name, 1) == 2


async def test_once():
    """The listener runs once, even with a recursive emission."""
    root = await setup()
    listener = Recorder()
    depth = []

    def recurse():
        """Emit the event again, once."""
        if not depth:
            depth.append(1)
            root.events.emit(event)

    root.events.on(event, recurse)
    root.events.once(event, listener)
    root.events.emit(event)
    root.events.emit(event)
    assert len(listener.calls) == 1


@pytest.mark.parametrize("mode", ["emit", "emit_async", "bail", "bail_async"])
async def test_listeners_changed_during_dispatch(mode):
    """Removed listeners are skipped, and added ones wait for the next dispatch."""
    root = await setup()
    removed, added = Recorder(), Recorder()

    def first():
        """Remove one listener and add another one during the dispatch."""
        off()
        root.events.on(event, added)

    root.events.on(event, first)
    off = root.events.on(event, removed)
    result = getattr(root.events, mode)(event)
    if mode.endswith("async"):
        await result
    assert (removed.calls, added.calls) == ([], [])


async def test_emit_collects_errors():
    """Every listener runs, and the errors are raised together."""
    root = await setup()
    last = Recorder()

    def fail():
        """Fail synchronously."""
        raise ValueError("boom")

    root.events.on(event, fail)
    root.events.on(event, last)
    with pytest.raises(ExceptionGroup, match='event "custom-event" failed') as info:
        root.events.emit(event)
    assert [str(error) for error in info.value.exceptions] == ["boom"]
    with pytest.raises(ExceptionGroup):
        await root.events.emit_async(event)
    assert len(last.calls) == 2


async def test_emit_reports_async_errors():
    """`emit()` starts async listeners, and reports their failures."""
    root = await setup()
    errors = capture_errors(root)

    async def fail():
        """Fail asynchronously."""
        raise ValueError("async")

    root.events.on(event, fail)
    root.events.emit(event)
    await sleep()
    assert [str(error) for error in errors] == ["async"]


async def test_unhandled_errors_are_logged(caplog):
    """Without an `error` listener, errors go to the `pycordis` logger."""
    root = await setup()

    def fail(ctx):
        """Fail to load."""
        raise ValueError("nobody listens")

    with pytest.raises(ValueError):
        await root.use(fail)
    assert "nobody listens" in caplog.text


async def test_emit_async_is_concurrent():
    """A listener does not wait for the previous one."""
    root = await setup()
    gate = asyncio.Event()

    async def opener():
        """Let the other listener continue."""
        gate.set()

    root.events.on(event, gate.wait)
    root.events.on(event, opener)
    await root.events.emit_async(event)


async def test_bail_returns_the_first_value():
    """`None` means that a listener does not decide."""
    root = await setup()
    last = Recorder()
    root.events.on("value", lambda value: None)
    root.events.on("value", lambda value: 0)
    root.events.on("value", last)
    assert root.events.bail("value", 1) == 0
    assert await root.events.bail_async("value", 1) == 0
    assert last.calls == []


async def test_cascade():
    """Listeners wrap the remaining chain, and may short-circuit it."""
    root = await setup()
    root.events.on("test", lambda value, next: next() + 1)
    off = root.events.on("test", lambda value, next: next() * 2)
    assert root.events.cascade("test", 5, lambda: 10) == 21
    off()
    root.events.on("test", lambda value, next: value)
    assert root.events.cascade("test", 5, lambda: 10) == 6


async def test_cascade_rejects_duplicate_next():
    """The rest of the chain runs at most once."""
    root = await setup()
    root.events.on("test", lambda next: (next(), next()))
    with pytest.raises(RuntimeError, match="next\\(\\) called multiple times"):
        root.events.cascade("test", lambda: None)


async def test_listener_is_an_effect_of_the_accessing_context():
    """A listener is removed with the component that registered it."""
    root = await setup()
    listener = Recorder()

    def component(ctx):
        """Register a listener on behalf of the component."""
        ctx.events.on(event, listener)

    from pycordis import Component

    fiber = root.use(Component.define(component, inject=["events"]))
    await fiber
    assert [item.label for item in fiber.get_effects()] == ['ctx.on("custom-event")']
    root.events.emit(event)
    await fiber.dispose()
    root.events.emit(event)
    assert len(listener.calls) == 1
    with pytest.raises(FiberError):
        fiber.ctx.on(event, listener)


async def test_global_events_of_the_context():
    """The global dispatch methods used by the primer are available on `ctx`."""
    root = Context()
    seen = []
    root.on("x", lambda value: seen.append(value))
    root.once("x", lambda value: seen.append(-value))
    root.emit("x", 1)
    await root.parallel("x", 2)
    assert seen == [1, -1, 2]
    root.on("y", lambda value: value)
    assert root.bail("y", 3) == 3
    assert await root.serial("y", 4) == 4
    root.on("z", lambda next: next() + 1)
    assert root.waterfall("z", lambda: 1) == 2


async def test_deprecated_internal_events_are_forwarded():
    """`internal/service` reaches the registry that dispatches the event."""
    root = Context()
    seen = []
    root.on("internal/service", lambda name, value: seen.append((name, value)))
    root.provide("foo", 1)
    assert seen == [("foo", 1)]


async def test_mixin_rejects_existing_methods():
    """A mixin does not overwrite a method."""

    class Host:
        """Have a method with the name of a mixed-in one."""

        def on(self):
            """Occupy the name."""

    with pytest.raises(TypeError, match='"on" is already defined'):
        EventEmitter.mixin(Host, "_events", ["on"])


async def test_register_hook():
    """`register` can wrap the listener of the default registration."""
    root = Context()
    emitter = EventEmitter(root, register=lambda ctx, name, listener, options, next: next(lambda: listener() + 1))
    emitter.on("x", lambda: 1)
    assert emitter.bail("x") == 2
