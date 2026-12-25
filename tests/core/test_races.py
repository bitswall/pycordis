"""Interleavings ported from upstream `service-dispose.spec.ts` and `config.spec.ts`, and a stress test."""

import asyncio
import random

import pytest
from pycordis import Component, Context, FiberState, Result, Service, UpdateSupersededError
from utils import Schema, capture_errors, ok, sleep


@pytest.mark.parametrize("action", ["consumer", "provider", "root"])
async def test_same_name_in_another_realm(action):
    """An injected binding is released even if the consumer provides the same name elsewhere."""
    root = Context()
    provider = root.use(lambda ctx: ctx.provide("foo", 1))
    await provider
    consumer = root.inject(["foo"], lambda ctx: ctx.isolate("foo").provide("foo", ctx.foo) and None)
    await consumer
    if action == "consumer":
        await consumer.dispose()
    if action != "root":
        await provider.dispose()
    await root.fiber.dispose()


async def test_transitive_dependencies_are_retained():
    """A provider waits for a consumer that itself waits for its dependents."""
    root = Context()
    gate = asyncio.Event()
    seq = []

    def middle(ctx):
        """Depend on `foo`, and provide `bar`."""
        ctx.provide("bar", 1)
        ctx.effect(lambda: lambda: seq.append(("middle", ctx.foo)))

    def leaf(ctx):
        """Depend on `bar` only."""
        async def dispose():
            """Use the service after a delay."""
            await gate.wait()
            seq.append(("leaf", ctx.bar))

        return dispose

    provider = root.use(lambda ctx: ctx.provide("foo", 1))
    await provider
    await root.inject(["foo"], middle)
    await root.inject(["bar"], leaf)
    disposing = provider.dispose()
    await sleep()
    assert seq == [] and not disposing.done()
    gate.set()
    await disposing
    assert seq == [("leaf", 1), ("middle", 1)]


@pytest.mark.parametrize("fail", [False, True])
async def test_dependencies_are_retained_during_setup_and_rollback(fail):
    """A provider waits for the load of its dependent, and for its rollback."""
    root = Context()
    capture_errors(root)
    gate = asyncio.Event()
    seq = []

    async def consumer(ctx):
        """Use the service while loading, and in the rollback."""
        ctx.effect(lambda: lambda: seq.append(ctx.foo))
        await gate.wait()
        seq.append(ctx.foo)
        if fail:
            raise ValueError("boom")

    withdraw = root.provide("foo", 1)
    fiber = root.inject(["foo"], consumer)
    await sleep()
    pending = withdraw()
    await sleep()
    assert not pending.done()
    gate.set()
    await pending
    assert seq == [1, 1]
    await fiber.settle()
    # a failure takes precedence over the missing service
    assert fiber.state is (FiberState.FAILED if fail else FiberState.PENDING)


async def test_child_injecting_the_service_of_its_parent():
    """The parent waits for a child that depends on it, without a deadlock."""
    root = Context()
    seq = []

    def parent(ctx):
        """Provide a service to a child of its own."""
        ctx.provide("foo", 1)
        ctx.effect(lambda: lambda: seq.append("parent"))

        async def dispose():
            """Use the service after a delay."""
            await sleep()
            seq.append(("child", child_ctx[0].foo))

        def child(ctx):
            """Depend on the service of the parent."""
            child_ctx.append(ctx)
            return dispose

        child_ctx = []
        ctx.inject(["foo"], child)

    fiber = root.use(parent)
    await sleep()
    await fiber.dispose()
    assert seq == [("child", 1), "parent"]


async def test_updates_are_coalesced_while_unloading():
    """Only the latest config is loaded after an unload."""
    root = Context()
    gate = asyncio.Event()
    applied = []

    def component(ctx, config):
        """Record the config, and take time to unload."""
        applied.append(config)
        return gate.wait

    fiber = root.use(component, 0)
    await fiber
    fiber.restart()
    first, second = fiber.update(1), fiber.update(2)
    assert fiber.state is FiberState.UNLOADING
    gate.set()
    await second
    with pytest.raises(UpdateSupersededError):
        await first
    await fiber
    assert applied == [0, 2]


async def test_newer_update_does_not_wait_for_the_original_validator():
    """A stalled validation is abandoned, and its late error is ignored."""
    root = Context()
    errors = capture_errors(root)
    original = asyncio.get_running_loop().create_future()
    applied = []

    async def validate(value):
        """Wait forever for the first config only."""
        return await original if value == 0 else ok(value)

    fiber = root.use(Component.define(lambda ctx, config: applied.append(config), Config=Schema(validate)), 0)
    assert fiber.state is FiberState.VALIDATING
    await fiber.update(1)
    await fiber
    original.set_exception(ValueError("obsolete"))
    await sleep()
    await fiber.dispose()
    assert (applied, errors) == ([1], [])


async def test_falls_back_to_an_earlier_valid_update():
    """An invalid latest update does not discard the earlier ones."""
    root = Context()
    gate = asyncio.Event()
    applied = []

    async def validate(value):
        """Reject the latest config after a delay."""
        if value == 2:
            await gate.wait()
            return Result(issues=[{"message": "bad"}])
        return ok(value)

    component = Component.define(lambda ctx, config: applied.append(config), Config=Schema(validate))
    fiber = root.use(component, 0)
    await fiber
    first, second = fiber.update(1), fiber.update(2)
    await sleep()
    assert not first.done()
    gate.set()
    await first
    with pytest.raises(TypeError, match="bad"):
        await second
    await fiber
    assert applied == [0, 1]


async def test_dispose_does_not_wait_for_a_stalled_validation():
    """Disposal interrupts the validating phase."""
    root = Context()
    fiber = root.use(Component.define(lambda ctx, config: None, Config=Schema(lambda value: asyncio.sleep(3600))), 0)
    await fiber.dispose()
    assert fiber.state is FiberState.DISPOSED


async def test_a_fiber_can_dispose_itself():
    """A component may request its own disposal while loading."""
    root = Context()
    seq = []

    async def component(ctx):
        """Request the disposal, and continue to load."""
        ctx.effect(lambda: lambda: seq.append("dispose"))
        ctx.fiber.dispose()
        await sleep()
        seq.append("loaded")

    fiber = root.use(component)
    await fiber.settle()
    assert (seq, fiber.state) == (["loaded", "dispose"], FiberState.DISPOSED)


async def test_derived_service():
    """`__cordis_extend__` derives an instance that keeps its caller."""
    root = Context()

    class Foo(Service):
        """Derive instances of itself with another tag."""

        tag = "base"

        def __init__(self, ctx):
            """Provide the service as `ctx.foo`."""
            super().__init__(ctx, "foo")

        def with_tag(self, tag):
            """Return an instance with the given tag."""
            return self.__cordis_extend__(tag=tag)

        def owner(self):
            """Return the fiber of the caller."""
            return self.ctx.fiber

    await root.use(Foo)
    seen = []
    fiber = root.inject(["foo"], lambda ctx: seen.append(ctx.foo.with_tag("x")))
    await fiber
    assert (seen[0].tag, root.foo.tag) == ("x", "base")
    assert seen[0].owner() is fiber


@pytest.mark.parametrize("seed", range(30))
async def test_random_operations(seed):
    """Whatever the interleaving, dependents never outlive a service and nothing leaks."""
    rng = random.Random(seed)
    root = Context()
    errors = capture_errors(root)
    names = ["a", "b", "c", "d"]
    # number of live effects by component, and services whose resources are open
    live = dict.fromkeys(range(8), 0)
    opened = set()

    def provider(index):
        """Create a component that provides one service and depends on some earlier ones."""
        # Services only depend on earlier ones, so the graph has no cycle.
        name, deps = names[index], names[:index][-rng.randint(0, 2) :] if index else []

        async def apply(ctx, config):
            """Check the dependencies, and provide the service while it is open."""
            for dep in deps:
                assert getattr(ctx, dep) in opened
            token = object()

            def setup():
                """Mark the service as open."""
                opened.add(token)
                live[index] += 1

                def close():
                    """Mark the service as closed."""
                    opened.discard(token)
                    live[index] -= 1

                return close

            ctx.effect(setup)
            ctx.provide(name, token)
            await asyncio.sleep(rng.choice([0, 0, 0.001]))

        return Component.define(apply, name=name, inject=deps)

    def consumer(index):
        """Create a component that depends on two services."""
        deps = rng.sample(names, 2)

        async def apply(ctx, config):
            """Count the instance, and check its services on disposal."""
            live[index] += 1

            async def dispose():
                """Check that the services are still open after a delay."""
                await asyncio.sleep(rng.choice([0, 0, 0.001]))
                live[index] -= 1
                for dep in deps:
                    # a service stays usable during the whole teardown of its dependents
                    assert getattr(ctx, dep) in opened

            yield dispose
            await asyncio.sleep(rng.choice([0, 0.001]))

        return Component.define(apply, name=f"consumer{index}", inject=deps)

    components = [provider(index) for index in range(4)] + [consumer(index) for index in range(4, 8)]
    fibers = [root.use(component, 0) for component in components]
    for step in range(60):
        index = rng.randrange(8)
        action = rng.choice(["restart", "update", "dispose", "use", "wait"])
        fiber = fibers[index]
        if action == "wait":
            await asyncio.sleep(rng.choice([0, 0.001]))
        elif fiber.is_disposed:
            if fiber.state is FiberState.DISPOSED:
                fibers[index] = root.use(components[index], step)
        elif action == "restart":
            fiber.restart()
        elif action == "update":
            fiber.update(step)
        elif action == "dispose":
            fiber.dispose()
    for fiber in fibers:
        await fiber.settle()
    assert all(count in (0, 1) for count in live.values())
    for index, fiber in enumerate(fibers):
        assert live[index] == (fiber.state is FiberState.ACTIVE)
    await root.fiber.dispose()
    assert errors == []
    assert set(live.values()) == {0} and opened == set()
    assert root[Context.services].store == {} and root[Context.services]._dependents == {}
    assert root[Context.components].entries() == [] and root.fiber.get_effects() == []
