"""Tests of the transactions, ported from upstream `packages/hmr/tests/{index,reconcile,modules}.spec.ts`."""

import asyncio
import importlib.machinery
import os
import sys
import types

import pycordis
import pytest
from pycordis import Context, FiberState
from pycordis_hmr import SkipReason
from pycordis_include import Include

# --------------------------------------------------------------------------
# Replacement
# --------------------------------------------------------------------------


async def test_replaces_a_component_in_place(app):
    """The fiber keeps its identity and config, and the old component unloads first."""
    app.component("comp.py", 1)
    await app.start()
    fibers = [app.root.use(app.load("comp"), config) for config in ("a", "b")]
    await asyncio.gather(*fibers)
    app.take()
    result = await app.change(app.component("comp.py", 2))
    assert result.settled == fibers and not result.aborted and not result.skipped
    assert sorted(app.take()) == sorted([("unload", 1), ("unload", 1), ("load", 2, "a"), ("load", 2, "b")])
    assert all(fiber.state is FiberState.ACTIVE for fiber in fibers)
    # the previous module still leads to the new component
    app.root.use(sys.modules["comp"], "c")
    await asyncio.sleep(0.01)
    assert app.take() == [("load", 2, "c")]


async def test_waits_for_the_old_component(app):
    """The new component starts after the old one has released its resources."""
    text = """
        import asyncio, sys
        def apply(ctx):
            sys.hmr_log.append("load")
            async def release():
                await asyncio.sleep(0.02)
                sys.hmr_log.append("released")
            return release
    """
    path = app.write("slow.py", text)
    await app.start()
    await app.root.use(app.load("slow"))
    await app.change(path)
    assert app.take() == ["load", "released", "load"]


@pytest.mark.parametrize(
    "head",
    ["from helper import value", "import helper\nvalue = helper.value", "from middle import value",
     "try:\n    import helper as other\nfinally:\n    value = other.value"],
)  # fmt: skip
async def test_follows_dependencies(app, head):
    """A component is replaced when a module that it imports changes."""
    app.write("helper.py", "value = 1")
    app.write("middle.py", "from helper import *")
    app.component("comp.py", "value", head)
    app.component("other.py", 0)
    await app.start()
    await app.root.use(app.load("comp"))
    await app.root.use(app.load("other"))
    other = sys.modules["other"]
    app.take()
    await app.change(app.write("helper.py", "value = 2"))
    assert app.take() == [("unload", 1), ("load", 2, None)]
    assert sys.modules["other"] is other


async def test_follows_imports_within_functions(app):
    """An import within a function counts, unlike one for type checkers only."""
    app.write("helper.py", "value = 1")
    app.write("types_only.py", "")
    app.component("comp.py", "get()", """
        from typing import TYPE_CHECKING
        if TYPE_CHECKING:
            import types_only
        def get():
            from helper import value
            return value
    """)  # fmt: skip
    await app.start()
    await app.root.use(app.load("comp"))
    app.load("types_only")
    app.take()
    assert not (await app.change(app.write("types_only.py", "x = 1"))).settled
    assert len((await app.change(app.write("helper.py", "value = 2"))).settled) == 1
    assert app.take()[-1] == ("load", 2, None)


async def test_replaces_a_service(app):
    """The users of a service get the new one."""
    text = """
        from pycordis import Service
        class Counter(Service):
            value = 1
            def __init__(self, ctx):
                super().__init__(ctx, "counter")
    """
    path = app.write("counter.py", text)
    app.component("user.py", "ctx['counter'].value", inject=["counter"])
    await app.start()
    await app.root.use(app.load("counter").Counter)
    # reads the service while unloading as well, so only the loads are compared
    await app.root.use(app.load("user"))
    app.write("counter.py", text.replace("value = 1", "value = 2"))
    await app.change(path)
    await asyncio.sleep(0.02)
    assert [item[1] for item in app.take() if item[0] == "load"] == [1, 2]


async def test_ignores_the_users_of_a_component(app):
    """A change of a module that merely imports a component does not reload that component."""
    app.write("impl.py", """
        import sys
        class Comp:
            def __init__(self, ctx):
                sys.hmr_log.append("impl")
    """)  # fmt: skip
    path = app.component("user.py", 1, "from impl import Comp")
    await app.start()
    await app.root.use(app.load("impl").Comp)
    await app.root.use(app.load("user"))
    assert len((await app.change(path)).settled) == 1
    assert app.take().count("impl") == 1


async def test_ignores_stale_bytecode(app):
    """A change within the same second and of the same size is noticed."""
    path = app.component("comp.py", 1)
    os.utime(path, (1_000_000_000, 1_000_000_000))
    await app.start()
    await app.root.use(app.load("comp"))
    app.take()
    app.component("comp.py", 2)
    os.utime(path, (1_000_000_000, 1_000_000_000))
    await app.change(path)
    assert app.take() == [("unload", 1), ("load", 2, None)]


async def test_directory(app):
    """A directory stands for all modules below it, but not for those of a similar name."""
    app.component("pkg/a.py", 1)
    app.component("pkg2/a.py", 2)
    await app.start()
    await app.root.use(app.load("pkg.a"))
    await app.root.use(app.load("pkg2.a"))
    app.take()
    await app.change(str(app.path / "pkg"))
    assert app.take() == [("unload", 1), ("load", 1, None)]


async def test_packages(app):
    """Submodules and their packages stay connected, whichever of them is replaced."""
    init = app.write("pkg/__init__.py", "from . import a")
    path = app.write("pkg/a.py", "value = 1")
    app.write("pkg/b.py", "")
    app.component("comp.py", "pkg.a.value", "import pkg.a")
    await app.start()
    pkg, b = app.load("pkg"), app.load("pkg.b")
    await app.root.use(app.load("comp"))
    app.take()
    await app.change(app.write("pkg/a.py", "value = 2"))
    assert app.take()[-1] == ("load", 2, None)
    assert sys.modules["pkg"] is not pkg and sys.modules["pkg"].a is sys.modules["pkg.a"]
    assert sys.modules["pkg.b"] is b and sys.modules["pkg"].b is b
    # the package stays, since it no longer imports the submodule
    await app.change(app.write("pkg/__init__.py", ""))
    pkg = sys.modules["pkg"]
    await app.change(app.write("pkg/a.py", "value = 3"))
    assert app.take()[-1] == ("load", 3, None)
    assert init and path and pkg.a is sys.modules["pkg.a"]


async def test_unused_module(app):
    """A module without component is imported again on its next use."""
    path = app.write("alone.py", "value = 1")
    await app.start()
    app.load("alone")
    result = await app.change(app.write("alone.py", "value = 2"))
    assert path and not result.settled and app.load("alone").value == 2


async def test_moved_component(app):
    """A component that moved to another module is found through the modules that import it."""
    text = """
        import sys
        class Comp:
            def __init__(self, ctx):
                sys.hmr_log.append({})
    """
    app.write("impl.py", text.format(1))
    app.write("entry.py", "from impl import Comp")
    await app.start()
    await app.root.use(app.load("entry").Comp)
    paths = app.write("impl.py", ""), app.write("impl2.py", text.format(2)), app.write("entry.py", "from impl2 import Comp")
    assert len((await app.change(*paths)).settled) == 1
    assert app.take() == [1, 2]


async def test_ambiguous_component(app):
    """Nothing happens if a component was split into several ones."""
    text = "class Comp:\n    def __init__(self, ctx): pass\n"
    app.write("impl.py", text)
    app.write("one.py", "from impl import Comp")
    app.write("two.py", "from impl import Comp")
    await app.start()
    fiber = app.root.use(app.load("one").Comp)
    await fiber
    before = app.load("two"), sys.modules["impl"]
    result = await app.change(app.write("impl.py", ""), app.write("one.py", text), app.write("two.py", text))
    assert [skip.reason for skip in result.skipped] == [SkipReason.AMBIGUOUS_EXPORT] and not result.settled
    assert set(result.skipped[0].modules) == {"impl", "one", "two"}
    assert before == (sys.modules["two"], sys.modules["impl"])


# --------------------------------------------------------------------------
# Failures
# --------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["def apply(:", "raise ValueError('oops')", "import missing_module", "value = 1", "apply = 1"])
async def test_aborts_on_failure(app, text):
    """The old component keeps running, until the file is fixed."""
    path = app.component("comp.py", 1)
    app.component("other.py", 1)
    await app.start()
    fiber = app.root.use(app.load("comp"))
    await fiber
    other = app.root.use(app.load("other"))
    await other
    app.take()
    module = sys.modules["comp"]
    app.write("comp.py", text)
    result = await app.change(path, app.component("other.py", 2))
    assert [abort.modules for abort in result.aborted] == [["comp"]] and result.aborted[0].error is not None
    # the other component is not affected
    assert result.settled == [other] and app.take() == [("unload", 1), ("load", 2, None)]
    assert sys.modules["comp"] is module and fiber.state is FiberState.ACTIVE
    app.component("comp.py", 3)
    assert (await app.change(path)).settled == [fiber]
    assert app.take() == [("unload", 1), ("load", 3, None)]


async def test_aborts_shared_modules_together(app):
    """Components that share a changed module are only replaced together."""
    app.write("pkg/__init__.py", "")
    app.write("pkg/shared.py", "value = 1")
    app.component("a.py", "value", "from pkg.shared import value")
    app.component("b.py", "value", "from pkg.shared import value")
    await app.start()
    await app.root.use(app.load("a"))
    await app.root.use(app.load("b"))
    app.take()
    shared, pkg = sys.modules["pkg.shared"], sys.modules["pkg"]
    # the new version of `b` does not import the shared module any more, while the running one does
    result = await app.hmr.reconcile(
        lambda: [app.write("pkg/shared.py", "value = 2"), app.write("b.py", "raise ValueError()")]
    )
    assert len(result.aborted) == 1 and set(result.aborted[0].modules) == {"a", "b", "pkg.shared"}
    assert app.take() == [] and sys.modules["pkg.shared"] is shared and pkg.shared is shared


async def test_aborts_a_new_importer(app):
    """A component that newly imports a module of a failed component is kept as well."""
    app.write("shared.py", "value = 1")
    app.component("a.py", 1)
    app.component("b.py", "value", "from shared import value")
    await app.start()
    await app.root.use(app.load("a"))
    await app.root.use(app.load("b"))
    app.take()
    result = await app.change(
        app.write("shared.py", "value = 2"),
        app.component("a.py", "value", "import fresh\nfrom shared import value"),
        app.write("fresh.py", "import shared"),
        app.write("b.py", "from shared import value\nraise ValueError()"),
    )
    assert len(result.aborted) == 1 and set(result.aborted[0].modules) == {"a", "b", "shared"} and app.take() == []
    # it was linked against the version that was dropped
    assert "fresh" not in sys.modules


async def test_failure_while_loading(app):
    """A component that fails to load is left failed, and replaced by the next change."""
    path = app.component("comp.py", 1)
    await app.start()
    fiber = app.root.use(app.load("comp"))
    await fiber
    app.component("comp.py", "1 / 0")
    assert (await app.change(path)).settled == [fiber] and fiber.state is FiberState.FAILED
    app.component("comp.py", 2)
    assert (await app.change(path)).settled == [fiber] and fiber.state is FiberState.ACTIVE


async def test_exit_during_import(app):
    """A module that ends the program leaves the modules as they were."""
    path = app.component("comp.py", 1)
    await app.start()
    await app.root.use(app.load("comp"))
    module = sys.modules["comp"]
    app.write("comp.py", "import sys; sys.exit(3)")
    with pytest.raises(SystemExit):
        await app.change(path)
    assert sys.modules["comp"] is module


# --------------------------------------------------------------------------
# Changes that need a restart
# --------------------------------------------------------------------------


async def test_skips_host_modules(app):
    """The framework itself is not replaced, while the other changes are applied."""
    path = app.component("comp.py", 1)
    await app.start()
    await app.root.use(app.load("comp"))
    context = sys.modules["pycordis.context"]
    result = await app.change(context.__file__, path)
    assert [(skip.modules, skip.reason) for skip in result.skipped] == [(["pycordis.context"], SkipReason.HOST_MODULE)]
    assert len(result.settled) == 1 and sys.modules["pycordis.context"] is context and pycordis.Context is Context


async def test_skips_extension_modules(app, monkeypatch):
    """An extension module cannot be loaded again."""
    path = app.write("native" + importlib.machinery.EXTENSION_SUFFIXES[0], "")
    module = types.ModuleType("native")
    module.__file__ = path
    monkeypatch.setitem(sys.modules, "native", module)
    await app.start()
    result = await app.change(path)
    assert [(skip.modules, skip.reason) for skip in result.skipped] == [(["native"], SkipReason.NATIVE_ADDON)]


# --------------------------------------------------------------------------
# Transactions
# --------------------------------------------------------------------------


async def test_transactions(app):
    """Transactions run one after another, and pass the error of the callback on."""
    await app.start()

    async def body(name, error=None):
        """Log both ends of the transaction."""
        app.log.append(name)
        await asyncio.sleep(0.01)
        app.log.append(name)
        if error:
            raise error
        return []

    async def nested():
        """Start a transaction within another one."""
        return await app.hmr.reconcile(lambda: [])

    results = await asyncio.gather(
        app.hmr.reconcile(lambda: body(1, KeyError("x"))),
        app.hmr.reconcile(lambda: body(2)),
        app.hmr.reconcile(nested),
        app.hmr.reconcile(lambda: ["relative.py"]),
        app.hmr.reconcile(lambda: []),
        return_exceptions=True,
    )
    assert app.take() == [1, 1, 2, 2]
    assert isinstance(results[0], KeyError) and results[1].settled == []
    assert isinstance(results[2], RuntimeError) and isinstance(results[3], ValueError)
    assert results[4].settled == []


# --------------------------------------------------------------------------
# Config files
# --------------------------------------------------------------------------


async def test_config_file(app):
    """Entries keep their configs, disabled ones get the new code later, and failed ones are tried again."""
    path = app.component("comp.py", 1)
    broken = app.write("broken.py", "def apply(:")
    config = app.write("cordis.yml", """
        - {id: a, name: ./comp.py, config: 1}
        - {id: b, name: ./comp.py, config: 2}
        - {id: c, name: ./comp.py, config: 3, disabled: true}
        - {id: d, name: ./broken.py}
        - {id: e, name: missing_component}
    """)  # fmt: skip
    await app.start()
    include = await app.root.use(Include, {"path": config})
    with pytest.raises(Exception):  # noqa: B017 - two entries fail
        await include.settle()
    fiber = include.resolve("a").fiber
    app.take()
    result = await app.change(app.component("comp.py", 2))
    assert sorted(app.take()) == [("load", 2, 1), ("load", 2, 2), ("unload", 1), ("unload", 1)]
    assert include.resolve("a").fiber is fiber and len(result.settled) == 2
    include.update("c", {"disabled": None})
    await include.resolve("c")
    assert app.take() == [("load", 2, 3)]
    # fixing the files is enough
    app.component("missing_component.py", "'e'")
    await app.change(app.component("broken.py", "'d'"), path)
    assert {item[1] for item in app.take() if item[0] == "load"} == {"d", "e", 2}
    await include.settle()


async def test_object_that_claims_to_be_a_module(app, monkeypatch):
    """Extension libraries such as `cryptography` register objects that `isinstance()` takes for modules."""

    class Pretender:
        """Reports the class of modules, like the libraries of `cffi`."""

        __slots__ = ()
        __class__ = types.ModuleType

    assert isinstance(Pretender(), types.ModuleType)
    monkeypatch.setitem(sys.modules, "pretender", Pretender())
    monkeypatch.setitem(sys.modules, "pretender.lib", Pretender())
    path = app.component("comp.py", 1, "import pretender")
    await app.start()
    await app.root.use(app.load("comp"))
    app.take()
    app.component("comp.py", 22, "import pretender")
    await app.change(path)
    assert app.take() == [("unload", 1), ("load", 22, None)]
