"""Ported from the tests of upstream `packages/spec`."""

import asyncio
import logging

import pytest
from pycordis import Component, Context, FiberState, Result, ValidationError
from pycordis_spec import PyExpr, RawValue, Spec, SpecHost, evaluate, import_component, interpolate


async def ticks(count=60):
    """Let the event loop run for some turns."""
    for _ in range(count):
        await asyncio.sleep(0)


class Host(SpecHost):
    """A host recording its notifications."""

    def __init__(self, ctx, base_dir=None):
        """Start without notifications."""
        super().__init__(ctx, base_dir)
        self.log = []

    def report(self, type, fiber, spec):
        """Record a lifecycle step."""
        self.log.append(type)

    def commit(self, spec, patch):
        """Record a write-back."""
        self.log.append(patch)


def setup(base_dir=None):
    """Create a root context with a spec host."""
    root = Context()
    host = Host(root, base_dir)
    root[Spec.host_key] = host
    return root, host


def recorder(seq, **options):
    """Create a component that records its configs and its disposal."""

    def apply(ctx, config):
        """Record the config and the disposal."""
        seq.append(config)
        return lambda: seq.append("dispose")

    return Component.define(apply, **options)


# expressions


def test_evaluate():
    """An expression sees declared services, `ctx`, `env` and builtins."""
    root = Context()
    root.provide("port", 80)
    assert evaluate(root, "port + 1") == 81
    assert evaluate(root, "[port + x for x in range(2)]") == [80, 81]
    assert evaluate(root, "(lambda: port)()") == 80
    assert evaluate(root, "ctx") is root
    assert evaluate(root, "env.get('PYCORDIS_MISSING', 'none')") == "none"
    assert evaluate(root, "set([1])") == {1}
    with pytest.raises(NameError):
        evaluate(root, "missing")
    with pytest.raises(SyntaxError):
        evaluate(root, "1 +")


def test_interpolate():
    """Nested expressions are evaluated, and raw values are kept."""
    root = Context()
    raw = [PyExpr("1")]
    value = {"a": [PyExpr("1 + 1"), 2], "b": RawValue(raw), "c": "text"}
    result = interpolate(root, value, ("config",))
    assert result == {"a": [2, 2], "b": raw, "c": "text"}
    assert result["b"] is raw


def test_expression_error_location():
    """The error tells which value failed and where it is written."""
    with pytest.raises(ZeroDivisionError) as info:
        interpolate(Context(), {"a": PyExpr("1 / 0")}, ("config",), lambda path: "app.yml:3:5")
    assert info.value.__notes__ == ["in the expression at config.a (app.yml:3:5)"]


# imports


async def test_import_component(tmp_path, register):
    """A name is a module, an attribute of a module, or a relative path."""
    component = recorder([])
    assert await import_component(register("item", component)) is component
    (tmp_path / "local.py").write_text("name = 'local'\ndef apply(ctx): pass\n")
    module = await import_component("./local.py", tmp_path)
    assert module.name == "local"
    assert await import_component("./local", tmp_path) is module
    assert await import_component("./local.py:apply", tmp_path) is module.apply
    package = tmp_path / "pack"
    package.mkdir()
    (package / "part.py").write_text("def apply(ctx): pass\n")
    (package / "__init__.py").write_text("from .part import apply as default\n")
    assert (await import_component("./pack", tmp_path)).__name__ == "apply"


async def test_import_errors(tmp_path):
    """A missing component is told apart from an error inside of it."""
    with pytest.raises(ModuleNotFoundError, match="cannot find component './none'"):
        await import_component("./none", tmp_path)
    with pytest.raises(ModuleNotFoundError, match="cannot find component 'no_such_module_x'"):
        await import_component("no_such_module_x")
    (tmp_path / "broken.py").write_text("import no_such_module_y\n")
    with pytest.raises(ModuleNotFoundError, match="No module named 'no_such_module_y'"):
        await import_component("./broken.py", tmp_path)
    # a failed import is not cached
    (tmp_path / "broken.py").write_text("def apply(ctx): pass\n")
    await import_component("./broken.py", tmp_path)
    (tmp_path / "empty.py").write_text("")
    with pytest.raises(TypeError, match="does not define a component"):
        await import_component("./empty.py", tmp_path)
    with pytest.raises(AttributeError):
        await import_component("./empty.py:thing", tmp_path)


# declarations


async def test_lifecycle(register):
    """A declaration loads its component, updates it, and unloads it."""
    root, host = setup()
    seq = []
    name = register("item", recorder(seq))
    fiber = root.use(Spec, {"id": "a", "name": name, "config": {"x": PyExpr("1 + 1")}})
    spec = await fiber
    await spec
    assert seq == [{"x": 2}]
    inner = spec.fiber
    await spec.update({"id": "a", "name": name, "config": 3})
    await spec
    assert spec.fiber is inner
    assert seq == [{"x": 2}, "dispose", 3]
    await spec.update({"id": "a", "name": name, "config": 3, "disabled": True})
    await spec
    assert spec.fiber is None and spec.state is None
    assert seq[-1] == "dispose"
    await spec.update({"id": "a", "name": name, "config": 3, "disabled": PyExpr("1 > 2")})
    await spec
    assert seq[-1] == 3
    await fiber.dispose()
    assert seq[-1] == "dispose"
    assert host.log == ["apply", "reload", "unload", "apply", "unload"]


async def test_disabled_expression_prevents_the_import():
    """A disabled component is not imported at all."""
    root, _ = setup()
    spec = await root.use(Spec, {"id": "a", "name": "no_such_module_x", "disabled": PyExpr("True")})
    await spec


async def test_invalid_declaration():
    """The structure of a declaration is validated."""
    root, _ = setup()
    for config, message in [
        ({"id": "a"}, "name is required"),
        ({"name": 1}, "name must be a string"),
        ({"name": "x", "disabled": "yes"}, "disabled must be a boolean"),
        ({"name": "x", "isolate": {"a": 1}}, "isolate.a must be true or a string"),
        ({"name": "x", "inject": [1]}, "inject.0 must be a string"),
        ({"name": "x", "inject": 1}, "inject must be an array or an object"),
        ({"name": "x", "confg": 1}, 'unknown key "confg"'),
    ]:
        with pytest.raises(ValidationError, match=message):
            await root.use(Spec, config)


async def test_import_failure_and_recovery(register, caplog):
    """A declaration fails with the import error, and recovers with a new name."""
    root, _ = setup()
    seq = []
    spec = await root.use(Spec, {"id": "a", "name": "no_such_module_x"})
    with pytest.raises(ModuleNotFoundError):
        await spec
    assert spec.state is FiberState.FAILED
    assert "no_such_module_x" in caplog.text
    await spec.update({"id": "a", "name": register("item", recorder(seq)), "config": 1})
    await spec
    assert seq == [1]


async def test_rename_waits_for_the_previous_component(register):
    """The replacement starts after the teardown of the old component."""
    root, _ = setup()
    seq = []

    def old(ctx):
        """Take time to unload."""
        async def dispose():
            """Record the end of the disposal after a delay."""
            await ticks()
            seq.append("old disposed")

        return dispose

    first, second = register("old", old), register("new", lambda ctx: seq.append("new"))
    spec = await root.use(Spec, {"id": "a", "name": first})
    await spec
    await spec.update({"id": "a", "name": second})
    await spec
    assert seq == ["old disposed", "new"]


async def test_inject_services_into_expressions(register):
    """Expressions can use the services declared by the entry."""
    root, _ = setup()
    seq = []
    name = register("item", recorder(seq))
    spec = await root.use(Spec, {"id": "a", "name": name, "inject": ["base"], "config": PyExpr("base * 2")})
    await spec
    assert spec.state is FiberState.PENDING
    assert spec.snapshot.missing == ["base"]
    withdraw = root.provide("base", 2)
    await spec
    assert seq == [4]
    await withdraw()
    await spec
    assert spec.state is FiberState.PENDING
    root.provide("base", 3)
    await spec
    assert seq == [4, "dispose", 6]
    await spec.update({"id": "a", "name": name, "config": 1})
    await spec
    assert seq[-1] == 1


async def test_undeclared_service_in_an_expression(register):
    """An expression cannot access a service that the entry does not declare."""
    root, _ = setup()
    await root.use(lambda ctx: ctx.provide("base", 2))
    spec = await root.use(Spec, {"id": "a", "name": register("item", recorder([])), "config": PyExpr("base")})
    with pytest.raises(AttributeError, match='cannot get property "base" without inject'):
        await spec


async def test_write_back(register):
    """Updates and disposal requested by the component change the declaration."""
    root, host = setup()
    seq = []
    name = register("item", recorder(seq))
    fiber = root.use(Spec, {"id": "a", "name": name, "config": 1})
    spec = await fiber
    await spec
    await spec.fiber.update(2)
    await spec
    assert seq == [1, "dispose", 2]
    assert spec.config == {"id": "a", "name": name, "config": 2} == fiber.config
    await spec.fiber.dispose()
    await spec
    assert spec.config["disabled"] is True
    assert [item for item in host.log if isinstance(item, dict)] == [{"config": 2}, {"disabled": True}]


async def test_no_write_back_on_shutdown(register):
    """Disposal from the outside does not disable the declaration."""
    root, host = setup()
    withdraw = root.provide("base", 1)
    fiber = root.use(Spec, {"id": "a", "name": register("item", recorder([])), "inject": ["base"]})
    spec = await fiber
    await spec
    await withdraw()
    await spec
    await fiber.dispose()
    assert not any(isinstance(item, dict) for item in host.log)


async def test_invalid_inner_config(register):
    """An invalid config fails the first load, and is rejected on update."""
    root, _ = setup()
    seq = []

    class Positive:
        """Accept positive numbers only."""

        @staticmethod
        def validate(value):
            """Return the value, or a problem."""
            return Result(value) if value > 0 else Result(issues=[{"message": "must be positive"}])

    name = register("item", recorder(seq, Config=Positive))
    spec = await root.use(Spec, {"id": "a", "name": name, "config": 0})
    with pytest.raises(ValidationError, match="must be positive"):
        await spec
    await spec.update({"id": "a", "name": name, "config": 1})
    await spec
    await spec.update({"id": "a", "name": name, "config": -1})
    await spec
    assert seq == [1]


async def test_intercept(register):
    """Interception metadata applies to the component, and changes in place."""
    root, _ = setup()
    seen = []

    def component(ctx, config):
        """Record the context."""
        seen.append(ctx)

    name = register("item", component)
    spec = await root.use(Spec, {"id": "a", "name": name, "intercept": {"http": {"x": PyExpr("1+1")}}})
    await spec
    assert seen[0][Context.intercept]["http"] == {"x": 2}
    await spec.update({"id": "a", "name": name, "intercept": {"http": {"x": 3}}})
    await spec
    assert len(seen) == 1 and seen[0][Context.intercept]["http"] == {"x": 3}


async def test_isolate(register):
    """Declarations share a service only within the same realm."""
    root, _ = setup()
    seen = []
    provider = register("provider", lambda ctx, config: ctx.provide("foo", config))
    consumer = register("consumer", Component.define(lambda ctx: seen.append(ctx.foo), inject=["foo"]))
    one = await root.use(Spec, {"id": "p1", "name": provider, "config": 1, "isolate": {"foo": "x"}})
    two = await root.use(Spec, {"id": "p2", "name": provider, "config": 2, "isolate": {"foo": "y"}})
    user = await root.use(Spec, {"id": "c", "name": consumer, "isolate": {"foo": "x"}})
    await asyncio.gather(one, two, user)
    assert seen == [1]
    inner = user.fiber
    await user.update({"id": "c", "name": consumer, "isolate": {"foo": "y"}})
    await user
    assert seen == [1, 2] and user.fiber is inner
    await user.update({"id": "c", "name": consumer, "isolate": {"foo": True}})
    await user
    assert user.state is FiberState.PENDING


async def test_isolate_moves_the_provider_in_place(register):
    """Changing the realm of a provider keeps its instance running."""
    root, _ = setup()
    loads = []
    seen = []

    def provide(ctx):
        """Count the loads, and provide the service."""
        loads.append(1)
        return ctx.provide("foo", object())

    provider = register("provider", provide)
    root.isolate("foo", Spec.realm("foo", "y")).inject(["foo"], lambda ctx: seen.append(ctx.foo))
    spec = await root.use(Spec, {"id": "p", "name": provider})
    await spec
    assert root.foo is not None and seen == []
    await spec.update({"id": "p", "name": provider, "isolate": {"foo": "y"}})
    await spec
    await ticks()
    assert root.foo is None and len(seen) == 1 and len(loads) == 1
    await root.fiber.dispose()
    assert root[Context.services].store == {}


async def test_strict_comparison_of_configs(register):
    """`1`, `True` and `1.0` are different configurations."""
    root, _ = setup()
    seq = []
    name = register("item", recorder(seq))
    spec = await root.use(Spec, {"id": "a", "name": name, "config": 1})
    await spec
    await spec.update({"id": "a", "name": name, "config": True})
    await spec
    assert seq[-1] is True


async def test_host_errors_are_logged(register, caplog):
    """A failing host does not affect the component."""
    root, host = setup()

    def fail(*args):
        """Fail like a broken host."""
        raise ValueError("host failure")

    host.report = fail
    spec = await root.use(Spec, {"id": "a", "name": register("item", recorder([]))})
    await spec
    assert "host failure" in caplog.text


async def test_cancelled_import_wakes_waiters(register, tmp_path):
    """Disabling a declaration while it waits for an old component settles it."""
    root, _ = setup()
    gate = asyncio.Event()
    first, second = register("old", lambda ctx: gate.wait), register("new", recorder([]))
    spec = await root.use(Spec, {"id": "a", "name": first})
    await spec
    await spec.update({"id": "a", "name": second})
    await ticks()
    assert spec.state is FiberState.UNLOADING
    await spec.update({"id": "a", "name": second, "disabled": True})
    gate.set()
    await asyncio.wait_for(asyncio.ensure_future(spec._wait()), 1)
    assert spec.state is None
