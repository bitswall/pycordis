"""Ported from the tests of upstream `packages/group`."""

import asyncio

import pytest
from pycordis import Context, FiberState, ValidationError
from pycordis_group import Group
from pycordis_spec import PyExpr, RawValue, Spec, SpecHost


@pytest.fixture
def seq(register):
    """Register a component `demo:item` that records its configs."""
    records = []

    def item(ctx, config):
        """Record the config and the disposal."""
        records.append(config)
        return lambda: records.append(("dispose", config))

    register("item", item)
    return records


def setup():
    """Create a root context with a spec host."""
    root = Context()
    root[Spec.host_key] = SpecHost(root)
    return root


def entry(id, config=None, **options):
    """Declare an item."""
    return {"id": id, "name": "demo:item", "config": config, **options}


async def test_reconcile(seq):
    """Only the children whose declaration changes are affected."""
    root = setup()
    fiber = root.use(Group, [entry("a", 1), entry("b", 2)])
    group = await fiber
    await group.settle()
    assert seq == [1, 2]
    seq.clear()
    await fiber.update([entry("c", 3), entry("b", 20), entry("a", 1)])
    await group.settle()
    assert sorted(map(str, seq)) == ["('dispose', 2)", "20", "3"]
    seq.clear()
    await fiber.update([entry("a", 1)])
    await group.settle()
    assert sorted(item[1] for item in seq) == [3, 20]
    await fiber.dispose()
    assert seq[-1] == ("dispose", 1)


async def test_validation(seq):
    """An invalid list is rejected as a whole, keeping the running children."""
    root = setup()
    fiber = root.use(Group, [entry("a", 1)])
    group = await fiber
    await group.settle()
    for config, message in [
        ({}, "group config must be an array"),
        ([{"name": "x"}], "id is required"),
        ([entry("a"), entry("a")], "duplicate id a"),
        ([1], "spec must be an object"),
    ]:
        with pytest.raises(ValidationError, match=message):
            await fiber.update(config)
    assert seq == [1]


async def test_requires_a_host():
    """A group cannot run outside a loader."""
    with pytest.raises(TypeError, match="spec host is not available"):
        await Context().use(Group, [])


async def test_settle_reports_failures(seq):
    """Every failure of a child is reported."""
    root = setup()
    group = await root.use(Group, [entry("a"), {"id": "b", "name": "no_such_module_x"}])
    with pytest.raises(ExceptionGroup, match="1 of 2 specs failed"):
        await group.settle()


async def test_write_back(seq):
    """The declaration of a group follows the changes made by its children."""
    root = setup()
    declarations = [entry("a", 1), entry("b", PyExpr("1 + 1"))]
    fiber = root.use(Group, RawValue(declarations))
    group = await fiber
    await group.settle()
    await group.resolve("a").fiber.update(5)
    await group.settle()
    assert fiber.config == RawValue([entry("a", 5), entry("b", PyExpr("1 + 1"))])
    assert declarations[0] == entry("a", 1)
    fiber.restart()
    await fiber
    await (await fiber).settle()
    assert seq[-2:] == [5, 2]


async def test_nested_groups(seq):
    """Disabling an outer group unloads all of its descendants."""
    root = setup()

    def outer(**options):
        """Return an outer group with the given options around an inner one."""
        inner = {"id": "inner", "name": "pycordis_group", "config": RawValue([entry("a", 1)])}
        return [{"id": "outer", "name": "pycordis_group", "config": RawValue([inner]), **options}]

    fiber = root.use(Group, outer())
    group = await fiber
    await group.settle()
    for _ in range(3):
        await asyncio.sleep(0.005)
    assert seq == [1]
    await fiber.update(outer(disabled=True))
    await group.settle()
    assert seq == [1, ("dispose", 1)]
    assert group.resolve("outer").state is None


async def test_dispose_waits_for_removed_children(register):
    """A child that is still unloading delays the disposal of its group."""
    root = setup()
    gate = asyncio.Event()
    register("slow", lambda ctx: gate.wait)
    fiber = root.use(Group, [{"id": "a", "name": "demo:slow"}])
    group = await fiber
    await group.settle()
    await fiber.update([])
    disposing = fiber.dispose()
    await asyncio.sleep(0.005)
    assert not disposing.done()
    gate.set()
    await disposing
    assert fiber.state is FiberState.DISPOSED
