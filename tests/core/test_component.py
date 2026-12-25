"""Ported from upstream `component.spec.ts`, `decorator.spec.ts` and `replace.spec.ts`."""

import types

import pytest
from pycordis import Component, Context, FiberError, FiberState, Inject, Service
from utils import Recorder, Schema, capture_errors, ok, sleep


async def test_apply_functional_component():
    """A function receives its context and its config."""
    root = Context()
    seen = []

    def component(ctx, config):
        """Record the arguments of the component."""
        seen.append((ctx, config))

    fiber = root.use(component, {"foo": "bar"})
    await fiber
    assert seen == [(fiber.ctx, {"foo": "bar"})]
    assert fiber.name == "component"


async def test_component_may_omit_config_parameter():
    """Python does not drop extra arguments, so the runtime adapts to the signature."""
    root = Context()
    seen = []
    await root.use(lambda ctx: seen.append(ctx), 1)
    assert len(seen) == 1


async def test_missing_config_keeps_the_default_value():
    """`None` does not override a default value or a captured variable."""
    root = Context()
    seen = []

    def component(ctx, config="default"):
        """Record the config, which has a default value."""
        seen.append(config)

    await root.use(component)
    await root.use(component, 1)
    assert seen == ["default", 1]


async def test_apply_object_and_module_component():
    """Any object with an `apply` function is a component, including a module."""
    root = Context()
    seen = []
    module = types.ModuleType("demo")
    module.name = "demo"
    module.apply = lambda ctx, config: seen.append(config)
    fiber = root.use(module, 1)
    await fiber
    await root.use(Component.define(lambda ctx, config: seen.append(config), name="x"), 2)
    assert seen == [1, 2]
    assert fiber.name == "demo"


async def test_plugin_is_an_alias_of_use():
    """The deprecated name keeps working."""
    root = Context()
    seen = []
    await root.plugin(lambda ctx, config: seen.append(config), 3)
    assert seen == [3]


@pytest.mark.parametrize("value", [None, {}, 1, "x"])
async def test_apply_invalid_component(value):
    """A value without an `apply` function is rejected."""
    with pytest.raises(TypeError, match="invalid component"):
        Context().use(value)


async def test_nested_components_are_disposed_with_their_parent():
    """Disposing a fiber disposes the fibers created in it."""
    root = Context()
    disposed = Recorder()

    def parent(ctx):
        """Create a child that returns a disposer."""
        ctx.use(lambda ctx: disposed)

    fiber = root.use(parent)
    await sleep()
    assert len(root[Context.components].entries()) == 2
    await fiber.dispose()
    assert len(disposed.calls) == 1
    assert len(root[Context.components].entries()) == 0


async def test_root_dispose_restarts_the_root():
    """The root fiber stays active with the same identity after disposal."""
    root = Context()
    disposed = Recorder()
    child = root.use(lambda ctx: disposed)
    await child
    await root.fiber.dispose()
    assert len(disposed.calls) == 1
    assert child.state is FiberState.DISPOSED
    assert root.fiber.state is FiberState.ACTIVE
    assert root.fiber.id == 0


async def test_class_component_and_service_init():
    """Awaiting a class component gives its instance after its init effect."""
    root = Context()
    seq = []

    class Foo:
        """Record its creation, its initialization and its disposal."""

        def __init__(self, ctx, config):
            """Store the config."""
            self.config = config
            seq.append("new")

        def __cordis_init__(self):
            """Record the initialization, and return the disposer."""
            seq.append("init")
            return lambda: seq.append("dispose")

    fiber = root.use(Foo, 5)
    instance = await fiber
    assert isinstance(instance, Foo) and instance.config == 5
    await fiber.dispose()
    assert seq == ["new", "init", "dispose"]


async def test_inject_decorator_on_class_and_method():
    """`Inject` declares services of a class, or defers a method until they are available."""
    root = Context()
    calls = []

    @Inject("foo")
    class Base(Service):
        """Provide the context to the methods of a subclass."""

        def __init__(self, ctx):
            """Provide the service as `ctx.base`."""
            super().__init__(ctx, "base")

    @Inject("bar", {"x": 1})
    class Derived(Base):
        """Defer a method until another service is available."""

        @Inject("qux")
        def method(self):
            """Record the service that the method waited for."""
            calls.append(self.ctx.qux)

    assert Inject.resolve(Base.inject) == {"foo": None}
    assert Inject.resolve(Derived.inject) == {"foo": None, "bar": {"x": 1}}
    fiber = root.use(Derived)
    root.provide("foo", 1)
    root.provide("bar", 2)
    await fiber
    assert calls == []
    withdraw = root.provide("qux", 3)
    await sleep()
    assert calls == [3]
    await withdraw()
    root.provide("qux", 4)
    await sleep()
    assert calls == [3, 4]


async def test_replace_swaps_the_implementation_in_place():
    """`replace` restarts the same fiber under the new component."""
    root = Context()
    seq = []

    def old(ctx, config):
        """Record the config, and the disposal of the first component."""
        seq.append(("old", config))
        return lambda: seq.append("dispose old")

    def new(ctx, config):
        """Record the config of the second component."""
        seq.append(("new", config))

    fiber = root.use(old, 1)
    await fiber
    assert root[Context.components].replace(old, new) == [fiber]
    await fiber
    assert seq == [("old", 1), "dispose old", ("new", 1)]
    # later uses of the old component are redirected
    await root.use(old, 2)
    assert seq[-1] == ("new", 2)


async def test_replace_takes_the_dependencies_of_the_new_component():
    """The fiber waits for the services that the new component requires."""
    root = Context()
    fiber = root.use(lambda ctx: None)
    await fiber
    old = fiber.runtime.callback
    new = Component.define(lambda ctx: None, inject=["foo"])
    root[Context.components].replace(old, new)
    await sleep()
    assert fiber.state is FiberState.PENDING
    root.provide("foo", 1)
    await fiber


async def test_replace_follows_chains_and_switches_back():
    """An implementation that becomes current again is no longer an alias."""
    root = Context()
    seq = []
    a, b, c = (lambda ctx: seq.append("a")), (lambda ctx: seq.append("b")), (lambda ctx: seq.append("c"))
    registry = root[Context.components]
    registry.replace(a, b)
    registry.replace(b, c)
    await root.use(a)
    registry.replace(a, a)
    await root.use(a)
    registry.replace(c, a)
    await root.use(a)
    assert seq[0] == "c"
    assert seq[-1] == "a"


async def test_replace_revalidates_the_config():
    """The config is validated with the schema of the new component."""
    root = Context()
    seen = []
    old = Component.define(lambda ctx, config: seen.append(config))
    new = Component.define(lambda ctx, config: seen.append(config), Config=Schema(lambda value: ok(value * 10)))
    fiber = root.use(old, 1)
    await fiber
    root[Context.components].replace(old, new)
    await fiber
    assert seen == [1, 10]
    assert fiber.config == 1


async def test_replace_restarts_a_failed_fiber():
    """Hot reload of a fixed component recovers the fiber."""
    root = Context()
    capture_errors(root)

    def broken(ctx):
        """Fail to load."""
        raise ValueError("boom")

    fiber = root.use(broken)
    with pytest.raises(ValueError, match="boom"):
        await fiber
    root[Context.components].replace(broken, lambda ctx: None)
    await fiber
    assert fiber.state is FiberState.ACTIVE


async def test_registry_events_and_listener_errors():
    """A failing listener is reported without interrupting registration."""
    root = Context()
    errors = capture_errors(root)
    transitions = []

    def broken(fiber):
        """Fail whenever a fiber is registered."""
        raise ValueError("listener")

    root[Context.components].on("fiber", broken)
    root[Context.components].on("status", lambda fiber, old: transitions.append((old, fiber.state)))
    fiber = root.use(lambda ctx: None)
    await fiber
    await fiber.dispose()
    assert len(errors) == 2
    assert transitions == [
        (FiberState.PENDING, FiberState.LOADING),
        (FiberState.LOADING, FiberState.ACTIVE),
        (FiberState.ACTIVE, FiberState.UNLOADING),
        (FiberState.UNLOADING, FiberState.DISPOSED),
    ]


async def test_use_on_a_dead_fiber_has_no_side_effects():
    """A component cannot be instantiated in a context that is not live."""
    root = Context()
    pending = root.inject(["never"], lambda ctx: None)
    child = Recorder()
    with pytest.raises(FiberError) as info:
        pending.ctx.use(child)
    assert info.value.code == "NOT_LIVE"
    assert not root[Context.components].has(child)
