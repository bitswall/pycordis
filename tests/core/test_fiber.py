"""Ported from upstream `fiber.spec.ts`, `config.spec.ts` and `task.spec.ts`."""

import asyncio

import pytest
from pycordis import (
    Component,
    Context,
    FiberError,
    FiberOptions,
    FiberState,
    Result,
    UpdateSupersededError,
    ValidationError,
)
from utils import Recorder, Schema, capture_errors, ok, sleep


async def test_failure_reverts_registered_effects():
    """A failed component leaves no effect behind."""
    root = Context()
    errors = capture_errors(root)
    dispose = Recorder()

    def component(ctx):
        """Fail after registering an effect."""
        ctx.effect(lambda: dispose)
        raise ValueError("boom")

    fiber = root.use(component)
    with pytest.raises(ValueError, match="boom"):
        await fiber
    assert fiber.state is FiberState.FAILED
    assert len(dispose.calls) == 1
    assert [str(error) for error in errors] == ["boom"]


async def test_cleanup_error_is_reported():
    """Disposal completes even if a disposer raises."""
    root = Context()
    errors = capture_errors(root)

    def fail():
        """Fail during the cleanup."""
        raise ValueError("cleanup")

    fiber = root.use(lambda ctx: ctx.effect(lambda: fail) and None)
    await fiber
    await fiber.dispose()
    assert fiber.state is FiberState.DISPOSED
    assert [str(error) for error in errors] == ["cleanup"]


async def test_dispose_starts_without_being_awaited():
    """Calling `dispose()` takes effect immediately, unlike a bare coroutine."""
    root = Context()
    fiber = root.use(lambda ctx: None)
    await fiber
    fiber.dispose()
    assert fiber.is_disposed
    assert fiber.state is FiberState.UNLOADING
    await sleep()
    assert fiber.state is FiberState.DISPOSED
    with pytest.raises(FiberError) as info:
        fiber.restart()
    assert info.value.code == "DISPOSED"
    with pytest.raises(FiberError):
        await fiber


async def test_cancelling_a_waiter_does_not_cancel_the_fiber():
    """`asyncio.timeout()` around a fiber only stops waiting."""
    root = Context()
    gate = asyncio.Event()

    async def component(ctx):
        """Load until the gate opens."""
        await gate.wait()

    fiber = root.use(component)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.01):
            await fiber
    assert fiber.state is FiberState.LOADING
    gate.set()
    await fiber
    assert fiber.state is FiberState.ACTIVE


async def test_restart():
    """A restart unloads and loads again."""
    root = Context()
    callback = Recorder()
    fiber = root.use(lambda ctx: callback())
    await fiber
    fiber.restart()
    await fiber
    assert len(callback.calls) == 2


async def test_restart_stops_an_outdated_async_generator():
    """The outdated generator is not advanced, and its last disposer is collected."""
    root = Context()
    started, release = asyncio.Event(), asyncio.Event()
    seq = []

    async def component(ctx):
        """Stay suspended in the first execution, and return at once in later ones."""
        seq.append("load")
        if len(seq) > 1:
            return
        started.set()
        await release.wait()
        yield lambda: seq.append("dispose")
        seq.append("outdated")

    fiber = root.use(component)
    await started.wait()
    fiber.restart()
    release.set()
    await fiber
    assert seq == ["load", "dispose", "load"]


async def test_failed_fiber_becomes_pending_without_dependencies():
    """A restart re-evaluates the dependencies."""
    root = Context()
    capture_errors(root)
    broken = [True]

    def component(ctx):
        """Fail as long as the component is broken."""
        if broken[0]:
            raise ValueError("boom")

    withdraw = root.provide("dep", 1)
    fiber = root.inject(["dep"], component)
    with pytest.raises(ValueError):
        await fiber
    await withdraw()
    assert fiber.state is FiberState.FAILED
    broken[0] = False
    fiber.restart()
    assert fiber.state is FiberState.PENDING
    with pytest.raises(FiberError, match="missing dep"):
        await fiber
    assert fiber.snapshot.missing == ["dep"]
    root.provide("dep", 2)
    await fiber


async def test_liveness_and_readiness():
    """Services stay available during an update, and are withdrawn on unload."""
    root = Context()
    load, started, update, unload = (asyncio.Event() for _ in range(4))

    async def component(ctx):
        """Provide a service, and take time to load, to update and to unload."""
        ctx.provide("svc", 1)

        async def listener(config, next):
            """Accept the update after a delay."""
            started.set()
            await update.wait()

        ctx.fiber.on("update", listener)
        await load.wait()
        return unload.wait

    fiber = root.use(component)
    assert (fiber.state, fiber.is_live, fiber.is_ready) == (FiberState.LOADING, True, False)
    assert root.get("svc") is None
    load.set()
    await fiber
    assert (fiber.is_live, fiber.is_ready) == (True, True)
    updating = fiber.update({})
    await started.wait()
    assert fiber.state is FiberState.UPDATING
    assert root.get("svc") == 1
    disposing = fiber.dispose()
    assert fiber.is_disposed and fiber.state is FiberState.UPDATING
    update.set()
    await updating
    await sleep()
    assert fiber.state is FiberState.UNLOADING
    assert root.get("svc") is None
    unload.set()
    await disposing
    assert fiber.state is FiberState.DISPOSED


@pytest.mark.parametrize("phase", ["loading", "unloading"])
async def test_binding_replaced_during_a_phase(phase):
    """The fiber cleans up and loads again with the new binding."""
    root = Context()
    gate = asyncio.Event()
    seen = []
    withdraw = root.provide("foo", 1)

    async def component(ctx):
        """Record the binding, and take time in the tested phase."""
        seen.append(ctx.foo)
        if phase == "loading" and len(seen) == 1:
            await gate.wait()
        return gate.wait if phase == "unloading" else None

    fiber = root.inject(["foo"], component)
    await sleep()
    withdraw()
    root.provide("foo", 2)
    gate.set()
    await fiber
    assert seen == [1, 2]


async def test_set_inject():
    """Removing a requirement keeps the execution, and adding one reloads it."""
    root = Context()
    callback = Recorder()
    root.provide("foo", 1)
    fiber = root.inject(["foo", "bar"], callback)
    assert fiber.state is FiberState.PENDING
    fiber.set_inject(["foo"])
    await fiber
    fiber.set_inject([])
    await fiber
    assert len(callback.calls) == 1
    fiber.set_inject(["foo"])
    await fiber
    assert len(callback.calls) == 2


async def test_tasks_and_signal():
    """Unloading aborts the signal, waits for tasks, and then reverts effects."""
    root = Context()
    seq = []

    async def work(signal):
        """Finish when the signal is aborted."""
        await signal.wait()
        seq.append("task")
        return 42

    def component(ctx):
        """Register an effect and start the task."""
        ctx.effect(lambda: lambda: seq.append("effect"))

    fiber = root.use(component)
    await fiber
    signal = fiber.signal
    signal.on_abort(lambda: seq.append("abort"))
    task = fiber.task(lambda: work(signal))
    await fiber.dispose()
    assert await task == 42
    assert seq == ["abort", "task", "effect"]
    assert fiber.signal.aborted
    with pytest.raises(FiberError):
        fiber.task(lambda: None)


async def test_update_reloads_by_default():
    """Without a listener, an update restarts the component."""
    root = Context()
    seen = []
    fiber = root.use(lambda ctx, config: seen.append(config), 1)
    await fiber
    await fiber.update(2)
    await fiber
    assert seen == [1, 2]


async def test_update_in_place():
    """A listener that does not call `next()` keeps the execution."""
    root = Context()
    seen = []

    def component(ctx, config):
        """Record the loads, and handle updates in place."""
        seen.append(("load", config))
        ctx.fiber.on("update", lambda config, next: seen.append(("update", config)))

    fiber = root.use(component, 1)
    await fiber
    await fiber.update(2)
    await fiber
    assert seen == [("load", 1), ("update", 2)]
    assert fiber.config == 2


async def test_async_update_listeners_can_await_next():
    """`await next()` works whatever the downstream listeners return."""
    root = Context()
    seen = []

    def component(ctx, config):
        """Record the loads, and register an async and a sync listener."""
        seen.append(config)

        async def listener(config, next):
            """Await the remaining listeners."""
            await next()

        ctx.fiber.on("update", listener)
        ctx.fiber.on("update", lambda config, next: next() and None)

    fiber = root.use(component, 1)
    await fiber
    await fiber.update(2)
    await fiber
    assert seen == [1, 2]


async def test_concurrent_updates():
    """The latest valid update supersedes the earlier pending ones."""
    root = Context()
    started, release = asyncio.Event(), asyncio.Event()
    applied = []

    def component(ctx, config):
        """Record the applied configs, and handle updates in place."""
        applied.append(config)

        async def listener(config, next):
            """Apply the config, after a delay for the first update."""
            if config == 1:
                started.set()
                await release.wait()
            applied.append(config)

        ctx.fiber.on("update", listener)

    fiber = root.use(component, 0)
    await fiber
    first = fiber.update(1)
    await started.wait()
    second, third = fiber.update(2), fiber.update(3)
    assert fiber.config == 1
    release.set()
    with pytest.raises(UpdateSupersededError):
        await second
    await asyncio.gather(first, third)
    await fiber
    assert applied == [0, 1, 3]


async def test_validation():
    """The component receives the validated config, and the fiber keeps the raw one."""
    root = Context()
    seen = []

    async def validate(value):
        """Accept a changed value asynchronously."""
        await sleep()
        return ok(value + 1)

    fiber = root.use(Component.define(lambda ctx, config: seen.append(config), Config=Schema(validate)), 1)
    assert fiber.state is FiberState.VALIDATING
    await fiber
    assert (seen, fiber.config) == ([2], 1)


async def test_validation_failure():
    """An invalid config fails the first load, and is rejected on update."""
    root = Context()
    capture_errors(root)

    def validate(value):
        """Reject values that are false."""
        return ok(value) if value else Result(issues=[{"message": "bad", "path": ["a", 0]}])

    component = Component.define(lambda ctx, config: None, Config=Schema(validate))
    failed = root.use(component, 0)
    with pytest.raises(ValidationError, match=r"bad \(at a\.0\)"):
        await failed
    # a valid update recovers the fiber
    await failed.update(1)
    await failed
    with pytest.raises(ValidationError):
        await failed.update(0)
    assert (failed.state, failed.config) == (FiberState.ACTIVE, 1)


async def test_invalid_schema_and_pydantic_like_schema():
    """A `Config` must follow the protocol, or offer `model_validate`."""
    root = Context()
    capture_errors(root)
    with pytest.raises(TypeError, match="Standard Schema"):
        await root.use(Component.define(lambda ctx, config: None, Config=object()))

    class Model:
        """Imitate the interface of a Pydantic model."""

        @classmethod
        def model_validate(cls, value):
            """Show that the value was validated."""
            return ("model", value)

    seen = []
    await root.use(Component.define(lambda ctx, config: seen.append(config), Config=Model), 1)
    assert seen == [("model", 1)]


async def test_update_on_disposed_fiber():
    """The returned future rejects instead of raising."""
    root = Context()
    fiber = root.use(lambda ctx: None)
    await fiber.dispose()
    with pytest.raises(FiberError) as info:
        await fiber.update(1)
    assert info.value.code == "DISPOSED"


async def test_options():
    """The hooks wrap validation, acceptance and disposal."""
    root = Context()
    seq = []
    options = FiberOptions(
        config=lambda fiber, config, validate: validate(config * 2),
        commit=lambda fiber, config: seq.append(("commit", config)),
        dispose=lambda fiber: seq.append("dispose"),
    )
    fiber = root.use(lambda ctx, config: seq.append(config), 1, options)
    await fiber
    await fiber.update(2)
    await fiber
    await fiber.dispose()
    assert seq == [2, ("commit", 2), 4, "dispose"]


async def test_get_stack_option():
    """A loader can describe where a component is declared."""
    root = Context()
    capture_errors(root)

    def component(ctx):
        """Fail to load."""
        raise ValueError("boom")

    fiber = root.use(component, None, FiberOptions(get_stack=lambda: ["app.yml:3:5"]))
    with pytest.raises(ValueError) as info:
        await fiber
    assert info.value.__notes__ == ["component used at app.yml:3:5"]


async def test_update_listener_failure():
    """A failing listener fails the fiber, and a new update recovers it."""
    root = Context()
    errors = capture_errors(root)

    def component(ctx, config):
        """Register a listener that fails."""
        def listener(config, next):
            """Fail to update."""
            raise ValueError("update")

        ctx.fiber.on("update", listener)

    fiber = root.use(component, 1)
    await fiber
    await fiber.update(2)
    with pytest.raises(ValueError, match="update"):
        await fiber
    assert len(errors) == 1
    await fiber.update(3)
    await fiber


async def test_use_requires_a_running_loop_and_the_owner_loop():
    """A context reports misuse from another thread or without a loop."""
    root = Context()

    def outside():
        """Call from a thread without the event loop of the context."""
        with pytest.raises(RuntimeError, match="event loop"):
            root.use(lambda ctx: None)

    await root.use(lambda ctx: None)
    await asyncio.to_thread(outside)
    assert len(root[Context.components].entries()) == 1


async def test_effects_are_rejected_from_another_thread():
    """The state of a context belongs to one thread."""
    root = Context()
    await root.use(lambda ctx: None)
    with pytest.raises(RuntimeError, match="Portal"):
        await asyncio.to_thread(root.effect, lambda: None)
