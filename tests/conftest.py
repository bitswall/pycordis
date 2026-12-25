"""Pytest hooks and fixtures shared by the tests of all packages."""

import asyncio  # runs coroutine tests
import inspect  # detects coroutine tests
import os  # sets the language
import pathlib  # locates the source directory
import sys  # exposes the source directory to the tests
import types  # creates modules for the loader tests

import pytest

# The tests run against the working tree, without installing the packages.
for source in sorted(pathlib.Path(__file__).resolve().parents[1].glob("packages/*/src")):
    sys.path.insert(0, str(source))

# The expected texts are English, whatever the language of the computer is.
os.environ["PYCORDIS_LANG"] = "en"

# Seconds after which a coroutine test is considered to be deadlocked, unless its module sets another limit.
TEST_TIMEOUT = 10


def pytest_pyfunc_call(pyfuncitem):
    """Run a coroutine test function on an event loop of its own."""
    # The test function that pytest is about to call.
    function = pyfuncitem.obj
    if not inspect.iscoroutinefunction(function):
        return None
    # The fixtures and parameters requested by the test.
    arguments = {name: pyfuncitem.funcargs[name] for name in pyfuncitem._fixtureinfo.argnames}

    async def main():
        """Fail a deadlocked test instead of blocking the whole run."""
        async with asyncio.timeout(getattr(pyfuncitem.module, "TEST_TIMEOUT", TEST_TIMEOUT)):
            await function(**arguments)

    asyncio.run(main())
    return True


@pytest.fixture(autouse=True)
def keep_language(monkeypatch):
    """Restore the language, which the command `run` passes on to the application."""
    monkeypatch.setenv("PYCORDIS_LANG", "en")


@pytest.fixture
def register(monkeypatch):
    """Return a function that makes a component importable as `demo:name`."""
    # Module holding the components of the current test.
    module = types.ModuleType("demo")
    monkeypatch.setitem(sys.modules, "demo", module)

    def add(name, component):
        """Expose `component`, and return the name used in a declaration."""
        setattr(module, name, component)
        return f"demo:{name}"

    return add
