"""Ported from upstream `isolate.spec.ts` and `intercept.spec.ts`."""

import pytest
from pycordis import Component, Context, Service, Symbol
from utils import EventService, Recorder, event, sleep


class Foo(Service):
    """A service exposing its effective interception metadata."""

    def __init__(self, ctx):
        """Provide the service as `ctx.foo`."""
        super().__init__(ctx, "foo")

    def config(self):
        """Resolve the metadata for the caller."""
        return self.__cordis_resolve_intercept__()


class Bar(Service):
    """A service that accesses `foo` on behalf of its caller."""

    inject = {"foo": {"a": 2}}

    def __init__(self, ctx):
        """Provide the service as `ctx.bar`."""
        super().__init__(ctx, "bar")

    def config(self):
        """Return the metadata that `foo` sees."""
        return self.ctx.foo.config()


async def test_isolated_context():
    """Each realm has a binding and dependents of its own."""
    root = Context()
    callback, dispose = Recorder(), Recorder()

    def apply(ctx):
        """Record the call, and return the disposer."""
        callback()
        return dispose

    component = Component.define(apply, inject=["foo"])
    first, second = root.isolate("foo"), root.isolate("foo")
    for ctx in (root, first, second):
        await ctx.use(component).settle()
    withdraw = root.provide("foo", 100)
    assert (root.foo, first.foo, second.foo) == (100, None, None)
    await sleep()
    assert (len(callback.calls), len(dispose.calls)) == (1, 0)
    first.provide("foo", 200)
    assert (root.foo, first.foo, second.foo) == (100, 200, None)
    await sleep()
    assert len(callback.calls) == 2
    withdraw()
    assert (root.foo, first.foo) == (None, 200)
    await sleep()
    assert (len(callback.calls), len(dispose.calls)) == (2, 1)


async def test_shared_label():
    """The same label joins two realms."""
    root = Context()
    label = Symbol("test")
    first, second = root.isolate("foo", label), root.isolate("foo", label)
    first.provide("foo", 200)
    assert (root.get("foo"), first.foo, second.foo) == (None, 200, 200)


async def test_injected_view_stops_at_an_isolation_boundary():
    """Isolating a name again hides the binding injected by an ancestor."""
    root = Context()
    root.provide("foo", "outer")
    results = []

    def access(ctx):
        """Record the service, or the error of the access."""
        try:
            results.append(ctx.foo)
        except AttributeError as error:
            results.append(str(error))

    async def outer(ctx):
        """Access the service directly, in a new realm, and in the current realm set again."""
        await ctx.use(access)
        await ctx.isolate("foo").use(access)
        await ctx.isolate("foo", ctx[Context.isolate]["foo"]).use(access)

    await root.inject(["foo"], outer)
    message = 'cannot get property "foo" without inject'
    assert results == ["outer", message, message]


async def test_own_provisions_and_injected_view_are_separate():
    """A fiber can inject a service and provide it in another realm."""
    root = Context()
    root.provide("foo", "outer")

    async def component(ctx):
        """Provide the service in two realms besides the injected one."""
        first, second = ctx.isolate("foo"), ctx.isolate("foo")
        withdraw = first.provide("foo", "first")
        second.provide("foo", "second")
        assert (ctx.foo, first.foo, second.foo) == ("outer", "first", "second")
        await withdraw()
        with pytest.raises(AttributeError):
            first.foo
        assert (ctx.foo, second.foo) == ("outer", "second")

    await root.inject(["foo"], component)
    await root.fiber.dispose()


async def test_isolated_event():
    """An event emitted for a service reaches the listeners of its realm only."""
    root = Context()
    await root.use(EventService)

    class Emitting(Service):
        """Emit an event for itself when it is created."""

        inject = ["events"]

        def __init__(self, ctx):
            """Provide the service as `ctx.foo`, and emit the event."""
            super().__init__(ctx, "foo")
            self.ctx.events.emit(self, event)

    ctx = root.isolate("foo")
    outer, inner = Recorder(), Recorder()
    root.events.on(event, outer)
    ctx.events.on(event, inner)
    await ctx.use(Emitting)
    assert (len(outer.calls), len(inner.calls)) == (0, 1)


async def test_intercepts_merge_from_outer_to_inner():
    """The innermost value of a key wins."""
    root = Context()
    await root.use(Foo)
    assert root.foo.config() == {}
    ctx = root.intercept("foo", {"a": 1, "b": 1}).intercept("foo", {"b": 2})
    assert ctx.foo.config() == {"a": 1, "b": 2}
    configs = []
    await root.intercept("foo", {"b": 2}).inject(
        {"foo": {"a": 1, "b": 1}}, lambda ctx: configs.append(ctx.intercept("foo", {"c": 3}).foo.config())
    )
    assert configs == [{"a": 1, "b": 2, "c": 3}]


async def test_injected_config_comes_from_the_declaring_fiber():
    """The nearest declaration applies, without merging outer ones."""
    root = Context()
    await root.use(Foo)
    configs = []

    async def outer(ctx):
        """Read the config in a child, and in one with a declaration of its own."""
        await ctx.use(lambda ctx: configs.append(ctx.foo.config()))
        await ctx.inject({"foo": {"b": 2}}, lambda ctx: configs.append(ctx.foo.config()))

    await root.inject({"foo": {"a": 1}}, outer)
    assert configs == [{"a": 1}, {"b": 2}]


async def test_injected_config_comes_from_the_def_site():
    """A service method uses the declaration of its service and the intercepts of its caller."""
    root = Context()
    await root.use(Foo)
    await root.use(Bar)
    assert root.intercept("foo", {"b": 1}).bar.config() == {"a": 2, "b": 1}


async def test_custom_merge():
    """A service can define how its metadata is merged."""
    root = Context()

    class Tagged(Foo):
        """Use lists as metadata."""

        def __cordis_merge_intercept__(self, *values):
            """Concatenate the lists."""
            return [tag for value in values for tag in value]

    await root.use(Tagged)
    configs = []
    await root.intercept("foo", ["outer"]).inject(
        {"foo": ["inject"]}, lambda ctx: configs.append(ctx.intercept("foo", ["inner"]).foo.config())
    )
    assert configs == [["inject", "outer", "inner"]]
