"""Repeated accesses reuse work, without changing what an access means."""

import gc
import inspect
import weakref

import pytest
from pycordis import Context, Service, symbols


class Foo(Service):
    """A service whose methods report how they are called."""

    def __init__(self, ctx):
        """Provide the service as `ctx.foo`."""
        super().__init__(ctx, "foo")

    def site(self):
        """Return the context seen by the method."""
        return self.ctx

    def outer(self):
        """Call another method of the service."""
        return self.site()

    def remember(self, key, value):
        """Store a property on the context of this call, and return the previous one."""
        previous = self.ctx[key]
        self.ctx[key] = value
        return previous

    def documented(self, value: int = 1) -> int:
        """Return a value."""
        return value


async def setup():
    """Create a root context providing `foo`."""
    root = Context()
    await root.use(Foo)
    return root


@pytest.fixture
def derived(monkeypatch):
    """Record every context that is created."""
    created = []
    original = Context._derive

    def record(self, meta):
        """Record the parent, then create the context."""
        created.append(self)
        return original(self, meta)

    monkeypatch.setattr(Context, "_derive", record)
    return created


async def test_held_service_reuses_its_method(derived):
    """Calling a method again creates no context."""
    root = await setup()
    foo = root.foo
    foo.site()
    derived.clear()
    assert foo.site is foo.site
    foo.site()
    foo.documented()
    assert derived == []


async def test_dispatch_needs_no_view(monkeypatch):
    """Dispatching an event does not create a view of the emitter."""
    root = await setup()
    seen = []
    root.on("event", seen.append)
    monkeypatch.setattr("pycordis.context.create_traceable", None)
    root.emit("event", 1)
    root.bail("event", 2)
    await root.parallel("event", 3)
    await root.serial("event", 4)
    root.waterfall("other", lambda: seen.append(5))
    assert seen == [1, 2, 3, 4, 5]


async def test_callers_stay_separate():
    """Every caller gets its own context, also after others have called."""
    root = await setup()
    sites = {}
    for name in ("a", "b"):
        await root.inject(["foo"], lambda ctx, name=name: sites.update({name: (ctx, ctx.foo)}))
    for _ in range(2):
        for ctx, foo in sites.values():
            assert foo.site().fiber is ctx.fiber
            assert foo.outer().fiber is ctx.fiber


async def test_properties_do_not_leak_between_calls():
    """A property stored on the context of a call is gone in the next call."""
    root = await setup()
    foo, key = root.foo, symbols.filter
    assert foo.remember(key, 1) is None
    assert foo.remember(key, 2) is None


async def test_instance_attribute_replaces_method():
    """An attribute assigned later takes precedence over the method."""
    root = await setup()
    foo = root.foo
    foo.site()
    foo.site = lambda: "instance"
    assert foo.site() == "instance"
    del foo.site
    assert foo.site().fiber is root.fiber


async def test_changed_class(monkeypatch):
    """A method replaced on the class is used at once."""
    root = await setup()
    foo = root.foo
    foo.documented()
    monkeypatch.setattr(Foo, "documented", lambda self: "patched")
    assert foo.documented() == "patched"
    monkeypatch.setattr(Foo, "documented", property(lambda self: "property"))
    assert foo.documented == "property"
    monkeypatch.setattr(Foo, "documented", staticmethod(lambda: "static"))
    assert foo.documented() == "static"


async def test_associated_service_replaces_method():
    """A service `foo:site` provided later hides the method `site`."""
    root = await setup()
    foo = root.foo
    foo.site()
    dispose = root.provide("foo:site", "associated")
    assert foo.site == "associated"
    await dispose()


async def test_changed_context_of_the_service():
    """A method sees the def site that the service currently has."""
    root = await setup()
    foo = root.foo
    first = foo.site()[symbols.shadow]
    other = first.extend({})
    raw = root[Context.services].store[root[Context.isolate]["foo"]].value
    raw.ctx = other
    assert foo.site()[symbols.shadow] is other


async def test_method_metadata():
    """A method looks like the function that defines it."""
    root = await setup()
    method = root.foo.documented
    assert (method.__name__, method.__doc__, method.__module__) == ("documented", "Return a value.", __name__)
    assert method.__qualname__ == "Foo.documented"
    assert str(inspect.signature(method)) == str(inspect.signature(Foo.documented))
    assert inspect.get_annotations(method) == inspect.get_annotations(Foo.documented)


async def test_views_are_freed_at_once():
    """A view that was used is freed without the garbage collector."""
    root = await setup()
    gc.disable()
    try:
        foo = root.foo
        foo.outer()
        ref = weakref.ref(foo)
        inner = weakref.ref(foo.site())
        del foo
        assert ref() is None and inner() is None
    finally:
        gc.enable()


async def consume(root):
    """Return the context and the fiber of a component that requires `foo`."""
    seen = []
    fiber = root.inject(["foo"], lambda ctx: seen.append(ctx) and None)
    await fiber
    return seen[0], fiber


async def test_component_reuses_its_service(derived):
    """A running component gets the same view of a service each time."""
    root = await setup()
    ctx, _ = await consume(root)
    ctx.foo.site()
    derived.clear()
    assert ctx.foo is ctx.foo
    ctx.foo.site()
    assert derived == []


async def test_reused_service_follows_its_value():
    """A value replaced by the provider is seen at once."""
    root = await setup()
    ctx, _ = await consume(root)
    provider = []
    await root.use(lambda ctx: provider.append(ctx) or ctx.provide("bar", Tagged(1)))
    seen = []
    await root.inject(["bar"], lambda ctx: seen.append(ctx) and None)
    assert seen[0].bar.tag == 1
    provider[0].set("bar", Tagged(2))
    assert seen[0].bar.tag == 2
    assert ctx.foo.site().fiber is ctx.fiber


class Tagged:
    """A traced object with a value."""

    __cordis_tracker__ = Service.Tracker(property="ctx")

    def __init__(self, tag):
        """Store the value."""
        self.tag = tag
        self.ctx = None


async def test_access_hooks_see_every_access():
    """A `get` listener runs for a service that was used before."""
    root = await setup()
    ctx, _ = await consume(root)
    assert ctx.foo
    names = []

    def listener(ctx, name, error, next):
        """Record the name of the service, and resolve it as usual."""
        names.append(name)
        return next()

    root[Context.services].on("get", listener)
    assert ctx.foo
    assert names == ["foo"]


async def test_own_property_hides_a_used_service():
    """A property defined on the context takes precedence over a service that was used before."""
    root = await setup()
    ctx, _ = await consume(root)
    assert ctx.foo
    ctx._own["foo"] = "own"
    assert ctx.foo == "own"


async def test_unloaded_component_loses_its_service():
    """An unloaded component can no longer access the service, nor keeps it alive."""

    root = await setup()
    class Bar(Foo):
        """A second service, which can be unloaded on its own."""

        def __init__(self, ctx):
            """Provide the service as `ctx.bar`."""
            Service.__init__(self, ctx, "bar")

    provider = root.use(Bar)
    await provider
    seen = []
    consumer = root.inject(["bar"], lambda ctx: seen.append(ctx) and None)
    await consumer
    assert seen[0].bar.site().fiber is consumer
    await provider.dispose()
    with pytest.raises(AttributeError):
        seen[0].bar  # noqa: B018 - the access is tested
    assert consumer._views == {}
