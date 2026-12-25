"""Ported from upstream `shadow.spec.ts`, `associate.spec.ts` and `invoke.spec.ts`."""

import asyncio
import inspect

import pytest
from pycordis import Component, Context, Service, symbols
from utils import capture_errors


class Inner(Service):
    """A service reporting how it is accessed."""

    def __init__(self, ctx):
        """Provide the service as `ctx.inner`."""
        super().__init__(ctx, "inner")
        self.origin = ctx

    def inspect(self):
        """Return the accessing def site and the def site of this service."""
        return getattr(self, symbols.caller), self.ctx[symbols.shadow]


class Outer(Service):
    """A service depending on `inner`."""

    inject = ["inner"]

    def __init__(self, ctx):
        """Provide the service as `ctx.outer`."""
        super().__init__(ctx, "outer")
        self.origin = ctx

    def inspect(self):
        """Access `inner` from a method of this service."""
        return self.ctx.inner.inspect()

    def derive(self):
        """Access `inner` from a derived context."""
        return self.ctx.extend({"tag": 1}).inner.inspect()

    def load(self, component):
        """Instantiate `component` on behalf of the caller."""
        return self.ctx.use(component)


async def setup():
    """Create a root context providing `inner` and `outer`."""
    root = Context()
    inner = await root.use(Inner)
    outer = await root.use(Outer)
    return root, inner, outer


async def test_def_site_governs_resolution():
    """A service method resolves services at its definition site."""
    root, inner, outer = await setup()
    results = [root.outer.inspect(), root.outer.derive()]
    await root.inject(["outer"], lambda ctx: results.extend([ctx.outer.inspect(), ctx.outer.derive()]))
    for caller, shadow in results:
        assert caller is outer.origin
        assert shadow is inner.origin


async def test_undeclared_access_in_a_service_method():
    """The root caller does not lend its permissions to the service."""
    root = Context()
    await root.use(Inner)

    class Sloppy(Service):
        """Use a service without declaring it."""

        def __init__(self, ctx):
            """Provide the service as `ctx.sloppy`."""
            super().__init__(ctx, "sloppy")

        def probe(self):
            """Access the undeclared service."""
            return self.ctx.inner

    await root.use(Sloppy)
    with pytest.raises(AttributeError, match='cannot get property "inner" without inject'):
        root.sloppy.probe()


async def test_shadow_is_stripped_for_components():
    """A component created by a service method belongs to the caller."""
    root, _, _ = await setup()
    errors = capture_errors(root)
    seen = []
    child = Component.define(lambda ctx: seen.append(ctx.inner), inject=["inner"])

    async def component(ctx):
        """Create a component through a service method."""
        fiber = ctx.outer.load(child)
        assert fiber.parent.fiber is ctx.fiber
        assert fiber.ctx[symbols.shadow] is None
        await fiber

    await root.inject(["outer"], component)
    assert isinstance(seen[0], Inner) and errors == []


async def test_associated_access():
    """`ctx.foo.bar` is `ctx["foo:bar"]`, governed by the accessing component."""
    root = Context()

    class Foo(Service):
        """Provide itself under any name, with an attribute."""

        def __init__(self, ctx, name="foo"):
            """Provide the service as `name`."""
            super().__init__(ctx, name)
            self.qux = 1

        def this(self):
            """Return the service as its methods see it."""
            return self

    await root.use(Component.define(lambda ctx: Foo(ctx) and None))
    fiber = root.use(Component.define(lambda ctx: Foo(ctx, "foo:bar") and None))
    await fiber
    assert isinstance(root.foo, Foo) and isinstance(root.foo.bar, Foo)
    assert root.foo.qux == 1
    root.foo.qux = 2
    assert root.foo.qux == 2
    assert root.foo.this() == root.foo

    def component(ctx):
        """Access the associated service without declaring it."""
        with pytest.raises(AttributeError, match='cannot get property "foo:bar" without inject'):
            ctx.foo.bar

    await root.inject(["foo"], component)
    await fiber.dispose()
    assert root.foo.bar is None


async def test_mixin():
    """Members of a service are forwarded onto the context or an associated type."""
    root = Context()

    class Session:
        """Receive members as an associated type."""

        __cordis_tracker__ = Service.Tracker(property="ctx", associate="session")

        def __init__(self, ctx):
            """Store the context."""
            self.ctx = ctx

    class Bar(Service):
        """Forward its members to the context and to sessions."""

        def __init__(self, ctx):
            """Provide the service as `ctx.bar`, and define the mixins."""
            super().__init__(ctx, "bar")
            ctx[Context.services].mixin("bar", {"answer": "session:answer", "level": "level"})
            self.level = 1

        def answer(self):
            """Return a constant."""
            return 42

    root.provide("current", Session(root))
    fiber = root.use(Bar)
    await fiber
    assert root.current.answer() == 42
    root.level = 5
    assert root.bar.level == 5
    await fiber.dispose()
    with pytest.raises(AttributeError):
        root.current.answer


async def test_python_protocols_are_forwarded():
    """Operators and `super()` work on a traced service."""
    root = Context()

    class Base(Service):
        """Hold some items."""

        def __init__(self, ctx):
            """Provide the service as `ctx.box`."""
            super().__init__(ctx, "box")
            self.items = [1, 2]

        def total(self):
            """Return the sum of the items."""
            return sum(self.items)

    class Box(Base):
        """Support operators, and extend a method of its base."""

        def __call__(self, value):
            """Call the service, which replaces upstream `Service.invoke`."""
            return self.ctx, value

        def __len__(self):
            """Return the number of items."""
            return len(self.items)

        def __getitem__(self, index):
            """Return an item."""
            return self.items[index]

        def __contains__(self, value):
            """Return whether an item exists."""
            return value in self.items

        async def __aenter__(self):
            """Enter the context manager."""
            return "entered"

        async def __aexit__(self, *info):
            """Leave the context manager."""
            return None

        async def fetch(self):
            """Return the total asynchronously."""
            await asyncio.sleep(0)
            return self.total()

        def total(self):
            """Return ten times the total of the base."""
            return super().total() * 10

    await root.use(Box)
    box = root.box
    assert len(box) == 2 and box[0] == 1 and 2 in box and list(box) == [1, 2]
    assert box.total() == 30 and await box.fetch() == 30
    assert inspect.iscoroutinefunction(box.fetch)
    async with box as value:
        assert value == "entered"
    assert box == root.box and hash(box) == hash(root.box) and bool(box)
    fibers = []
    fiber = root.inject(["box"], lambda ctx: fibers.append(ctx.box(1)[0].fiber))
    await fiber
    assert fibers == [fiber]


async def test_no_shadow_tracker():
    """A `no_shadow` object sees the use site only."""
    root = Context()

    class Probe:
        """Report how it is accessed."""

        __cordis_tracker__ = Service.Tracker(property="ctx", no_shadow=True)

        def __init__(self, ctx):
            """Store the context."""
            self.ctx = ctx

        def inspect(self):
            """Return the def site and the fiber of the caller."""
            return self.ctx[symbols.shadow], self.ctx.fiber

    root.provide("probe", Probe(root))
    seen = []
    fiber = root.inject(["probe"], lambda ctx: seen.append(ctx.probe.inspect()))
    await fiber
    assert seen == [(None, fiber)]
