"""Ported from upstream `service.spec.ts`, `service-dispose.spec.ts`, `reflect.spec.ts` and `std.spec.ts`."""

import asyncio

import pytest
from pycordis import Context, FiberState, Service
from utils import Counter, Recorder, capture_errors, sleep


async def test_dependents_wait_for_service_init():
    """A service is available once its component is active."""
    root = Context()
    gate = asyncio.Event()

    class Foo(Service):
        """Take time to initialize."""

        def __init__(self, ctx):
            """Provide the service as `ctx.foo`."""
            super().__init__(ctx, "foo")

        async def __cordis_init__(self):
            """Wait for the gate."""
            await gate.wait()

    callback = Recorder()
    root.inject(["foo"], callback)
    root.use(Foo)
    await sleep()
    assert callback.calls == []
    gate.set()
    await sleep()
    assert len(callback.calls) == 1


async def test_traceable_effect():
    """An effect of a service method belongs to the fiber that calls it."""

    class Foo(Service):
        """Use another service on behalf of its caller."""

        inject = ["counter"]

        def __init__(self, ctx):
            """Provide the service as `ctx.foo`."""
            super().__init__(ctx, "foo")

        @property
        def value(self):
            """Return the value of the counter."""
            return self.ctx.counter.value

        def increase(self):
            """Increase the counter until the caller unloads."""
            return self.ctx.counter.increase()

    root = Context()
    root.provide("counter")
    root.set("counter", Counter(root))
    await root.use(Foo)
    root.foo.increase()
    assert root.foo.value == 1
    fiber = root.inject(["foo"], lambda ctx: ctx.foo.increase() and None)
    await fiber
    assert root.foo.value == 2
    await fiber.dispose()
    assert root.foo.value == 1


async def test_dependents_are_disposed_before_their_provider():
    """Dependents can use the service during their whole teardown."""
    root = Context()
    seq = []

    class Foo(Service):
        """Know whether it is active."""

        def __init__(self, ctx):
            """Provide the service as `ctx.foo`, inactive at first."""
            super().__init__(ctx, "foo")
            self.active = False

        def __cordis_init__(self):
            """Activate the service until it is disposed."""
            self.active = True

            def dispose():
                """Deactivate the service."""
                self.active = False
                seq.append("foo")

            yield dispose

    def dependent(ctx):
        """Use the service during the disposal."""
        async def dispose():
            """Record the state of the service after a delay."""
            await sleep()
            seq.append(("dependent", ctx.foo.active))

        ctx.effect(lambda: dispose)

    fiber = root.use(Foo)
    root.inject(["foo"], dependent)
    await sleep()
    fiber.restart()
    await fiber
    assert seq == [("dependent", True), "foo"]


async def test_cycle_free_diamond_shutdown():
    """The root can dispose a graph of dependent components."""
    root = Context()
    seq = []

    def provider(name, *deps):
        """Register a component that provides `name` and depends on `deps`."""
        def apply(ctx):
            """Provide the service, and record the disposal."""
            ctx.provide(name, name)
            ctx.effect(lambda: lambda: seq.append(name))

        root.inject(list(deps), apply)

    provider("d", "b", "c")
    provider("b", "a")
    provider("c", "a")
    provider("a")
    await sleep()
    assert root.d == "d"
    await root.fiber.dispose()
    assert seq[0] == "d" and seq[-1] == "a" and sorted(seq) == ["a", "b", "c", "d"]


async def test_get_exposes_a_loading_provider_to_its_own_fiber_only():
    """Other fibers do not see a provider before it is ready."""
    root = Context()
    gate = asyncio.Event()
    seen = []

    async def component(ctx):
        """Look up the service from its provider and from a child while loading."""
        ctx.provide("foo", 1)
        seen.append(ctx.get("foo"))
        ctx.use(lambda ctx: seen.append(ctx.get("foo")))
        await gate.wait()

    provider = root.use(component)
    await sleep()
    assert provider.state is FiberState.LOADING
    assert seen == [1, 1]
    assert root.get("foo") is None
    gate.set()
    await provider
    assert root.get("foo") == 1


async def test_access_errors():
    """A component may only access what it declares."""
    root = Context()
    await root.use(lambda ctx: ctx.provide("foo", 1))
    messages = []

    def component(ctx):
        """Record the error of each forbidden access."""
        for action in (lambda: ctx.foo, lambda: ctx.bar, lambda: setattr(ctx, "bar", 1)):
            with pytest.raises(AttributeError) as info:
                action()
            messages.append(str(info.value))
        assert "foo" in ctx and "bar" not in ctx

    await root.use(component)
    assert messages == [
        'cannot get property "foo" without inject',
        'cannot get property "bar" without inject',
        'cannot set property "bar" without provide',
    ]


async def test_access_in_inactive_context():
    """A declared service cannot be read before the component loads."""
    root = Context()
    fiber = root.inject(["foo"], lambda ctx: None)
    with pytest.raises(AttributeError, match='cannot get required service "foo" in inactive context'):
        fiber.ctx.foo


async def test_provide_conflicts():
    """A realm has one provider, and members of `Context` are reserved."""
    root = Context()
    errors = capture_errors(root)
    root.provide("foo", 1)
    with pytest.raises(ValueError, match='service "foo" has been registered at <root>'):
        root.provide("foo", 2)
    with pytest.raises(ValueError, match="already declared"):
        root.provide("effect", 2)
    assert errors == []


async def test_set():
    """Only the providing fiber can replace the value."""
    root = Context()
    root.provide("foo", 1)
    root.foo = 2
    assert root.foo == 2

    def component(ctx):
        """Try to replace the service of another fiber."""
        with pytest.raises(ValueError, match="in multiple fibers"):
            ctx.foo = 3

    await root.use(component)


async def test_check_predicate():
    """A dependent waits until the predicate admits it."""
    root = Context()
    allowed = []

    class Foo(Service):
        """Be available only when it is allowed."""

        def __init__(self, ctx):
            """Provide the service as `ctx.foo`."""
            super().__init__(ctx, "foo")

        def __cordis_check__(self):
            """Return whether the service is allowed."""
            return bool(allowed)

    await root.use(Foo)
    fiber = root.inject(["foo"], lambda ctx: None)
    assert fiber.state is FiberState.PENDING
    allowed.append(1)
    root[Context.services].notify(["foo"])
    await fiber


async def test_withdraw_one_binding():
    """Withdrawing waits for the dependents of this binding only."""
    root = Context()
    gate = asyncio.Event()
    withdraw_foo = root.provide("foo", 1)
    withdraw_bar = root.provide("bar", 1)
    await root.inject(["bar"], lambda ctx: gate.wait)
    await withdraw_foo()
    pending = withdraw_bar()
    await sleep()
    assert not pending.done()
    gate.set()
    await pending


async def test_std_namespace():
    """`ctx.std.foo` is `ctx["std:foo"]`."""
    root = Context()
    await root.use(lambda ctx: ctx.provide("std:foo", 1))
    assert root.std.foo == 1
    seen = []
    await root.inject(["std:foo"], lambda ctx: seen.append(ctx.std.foo))
    assert seen == [1]

    def component(ctx):
        """Access the service without declaring it."""
        with pytest.raises(AttributeError, match="std:foo"):
            ctx.std.foo

    await root.use(component)
