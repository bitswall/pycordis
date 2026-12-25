"""Fixtures of the hot reload tests."""

import importlib
import os
import sys
import textwrap

import pytest
from pycordis import Context
from pycordis_hmr import Hmr


class App:
    """A directory of modules, and an application that uses them."""

    def __init__(self, path):
        """Use the directory `path`."""
        self.path = path
        self.root = Context()
        # what the components of the test report, see `sys.hmr_log`
        self.log = sys.hmr_log = []

    def write(self, name, text):
        """Write a module, and return its path."""
        file = self.path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(textwrap.dedent(text), encoding="utf-8")
        return str(file)

    def component(self, name, value, head="", inject=None):
        """Write a module whose component logs its config and `value`, an expression."""
        return self.write(name, f"""
import sys
{textwrap.dedent(head)}
inject = {inject!r}
def apply(ctx, config=None):
    sys.hmr_log.append(("load", {value}, config))
    return lambda: sys.hmr_log.append(("unload", {value}))
""")

    def load(self, name):
        """Import a module."""
        importlib.invalidate_caches()
        return importlib.import_module(name)

    async def start(self, **config):
        """Start hot reload."""
        self.hmr = await self.root.use(Hmr, config or None)
        return self.hmr

    async def change(self, *paths):
        """Reload the changed files."""
        return await self.hmr.reconcile(lambda: paths)

    def take(self):
        """Return and clear the log."""
        items, self.log[:] = list(self.log), []
        return items


@pytest.fixture
def app(tmp_path, monkeypatch):
    """Return an application, whose modules are forgotten afterwards."""
    before = set(sys.modules)
    monkeypatch.syspath_prepend(str(tmp_path))
    yield App(tmp_path)
    for name in set(sys.modules) - before:
        # a directory without __init__.py has only a search path
        module = sys.modules[name]
        file = getattr(module, "__file__", None) or next(iter(getattr(module, "__path__", ())), None)
        if file and os.path.realpath(file).startswith(os.path.realpath(tmp_path)):
            del sys.modules[name]
    del sys.hmr_log
